"""Local creative media validation and optional frame extraction.

Semantic observations in media_observations.json are explicitly manual observations.
Image dimensions/hashes are deterministic metadata, not image understanding.
"""
from __future__ import annotations
import hashlib, json, shutil, subprocess, os, re
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'dataset'
OBS=Path(__file__).with_name('media_observations.json')

def observations():
    return json.loads(OBS.read_text(encoding='utf-8'))

def inspect_catalog_asset(relative_path: str) -> dict:
    """Verify a local file and return metadata plus any manually reviewed note."""
    path=(DATA/relative_path).resolve()
    if DATA.resolve() not in path.parents:
        return {'exists':False,'error':'media path escapes dataset root'}
    if not path.is_file(): return {'exists':False,'error':'asset file is missing'}
    raw=path.read_bytes(); result={'exists':True,'relative_path':relative_path,'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
    if path.suffix.lower() in ('.jpg','.jpeg','.png','.webp'):
        try:
            from PIL import Image
            with Image.open(path) as im:
                im.verify()
            with Image.open(path) as im:
                result.update({'kind':'image','format':im.format,'width':im.width,'height':im.height,'mode':im.mode})
        except ImportError:
            result.update({'kind':'image','metadata_status':'Pillow not installed'})
        except Exception as exc:
            result.update({'kind':'image','metadata_status':'decode_error','error':str(exc)[:180]})
    elif path.suffix.lower()=='.mp4':
        info=mp4_video_info(path)
        result.update({'kind':'video',**info,'decoder_available':bool(shutil.which('ffmpeg') or vlc_executable())})
    notes=observations()
    result['manual_observation']=notes.get(relative_path) or notes.get(relative_path.removeprefix('media/'))
    return result

def extract_video_frames(relative_path: str, timestamps_seconds: list[float], output_dir: str|Path) -> list[dict]:
    """Extract requested frames with FFmpeg or VLC; never claim success otherwise."""
    ffmpeg=shutil.which('ffmpeg')
    if not ffmpeg:
        return [{'timestamp_seconds':t,'status':'unavailable','reason':'Neither FFmpeg nor VLC is installed'} for t in timestamps_seconds] if not vlc_executable() else _extract_with_vlc(relative_path,timestamps_seconds,output_dir)
    source=(DATA/relative_path).resolve()
    if DATA.resolve() not in source.parents or not source.is_file():
        return [{'timestamp_seconds':t,'status':'error','reason':'invalid or missing media path'} for t in timestamps_seconds]
    out=Path(output_dir);out.mkdir(parents=True,exist_ok=True);results=[]
    for t in timestamps_seconds:
        frame=out/f"{source.stem}-{t:.3f}s.png"
        proc=subprocess.run([ffmpeg,'-nostdin','-loglevel','error','-ss',str(max(0,t)),'-i',str(source),'-frames:v','1','-y',str(frame)],capture_output=True,text=True)
        results.append({'timestamp_seconds':t,'status':'extracted' if proc.returncode==0 and frame.exists() else 'error','path':str(frame) if frame.exists() else None,'error':proc.stderr[-500:] if proc.returncode else None})
    return results

def vlc_executable():
    configured=os.environ.get('VLC_EXE')
    choices=[configured,r'C:\Program Files\VideoLAN\VLC\vlc.exe',r'C:\Program Files (x86)\VideoLAN\VLC\vlc.exe']
    return next((x for x in choices if x and Path(x).is_file()),None)

def _mp4_boxes(data,start,end):
    pos=start
    while pos+8<=end:
        size=int.from_bytes(data[pos:pos+4],'big');kind=data[pos+4:pos+8].decode('latin1');head=8
        if size==1:
            if pos+16>end:break
            size=int.from_bytes(data[pos+8:pos+16],'big');head=16
        elif size==0:size=end-pos
        if size<head or pos+size>end:break
        yield kind,pos+head,pos+size
        pos+=size

def mp4_video_info(path):
    """Read ISO BMFF sample timing for an approximate frame/time mapping."""
    data=Path(path).read_bytes();top=list(_mp4_boxes(data,0,len(data)));moov=next(((a,b) for k,a,b in top if k=='moov'),None)
    if not moov:return {'fps_estimate':None,'duration_seconds':None,'metadata_status':'no moov box'}
    for kind,ta,tb in _mp4_boxes(data,*moov):
        if kind!='trak':continue
        trak=list(_mp4_boxes(data,ta,tb));mdia=next(((a,b) for k,a,b in trak if k=='mdia'),None)
        if not mdia:continue
        md=list(_mp4_boxes(data,*mdia));hdlr=next(((a,b) for k,a,b in md if k=='hdlr'),None)
        if not hdlr or data[hdlr[0]+8:hdlr[0]+12]!=b'vide':continue
        mdhd=next(((a,b) for k,a,b in md if k=='mdhd'),None);minf=next(((a,b) for k,a,b in md if k=='minf'),None)
        if not mdhd or not minf:continue
        p=mdhd[0];version=data[p]
        if version==1:timescale=int.from_bytes(data[p+20:p+24],'big');duration=int.from_bytes(data[p+24:p+32],'big')
        else:timescale=int.from_bytes(data[p+12:p+16],'big');duration=int.from_bytes(data[p+16:p+20],'big')
        minf_boxes=list(_mp4_boxes(data,*minf));stbl=next(((a,b) for k,a,b in minf_boxes if k=='stbl'),None)
        stts=next(((a,b) for k,a,b in _mp4_boxes(data,*stbl) if k=='stts'),None) if stbl else None
        if not stts or not timescale:return {'fps_estimate':None,'duration_seconds':duration/timescale if timescale else None,'metadata_status':'sample timing missing'}
        p=stts[0]+4;entries=int.from_bytes(data[p:p+4],'big');p+=4;frames=0;units=0
        for _ in range(entries):
            if p+8>stts[1]:break
            count=int.from_bytes(data[p:p+4],'big');delta=int.from_bytes(data[p+4:p+8],'big');frames+=count;units+=count*delta;p+=8
        seconds=units/timescale if units else duration/timescale
        return {'fps_estimate':round(frames/seconds,6) if seconds else None,'duration_seconds':round(seconds,4),'metadata_status':'read from MP4 stts/mdhd'}
    return {'fps_estimate':None,'duration_seconds':None,'metadata_status':'video track not found'}

def _extract_with_vlc(relative_path,timestamps_seconds,output_dir):
    path=(DATA/relative_path).resolve();vlc=vlc_executable()
    if not vlc or DATA.resolve() not in path.parents or not path.is_file():return [{'timestamp_seconds':t,'status':'error','reason':'VLC or media path unavailable'} for t in timestamps_seconds]
    info=mp4_video_info(path);fps=info.get('fps_estimate') or 30
    target=Path(output_dir);target.mkdir(parents=True,exist_ok=True)
    temp=target/(path.stem+'-allframes');temp.mkdir(exist_ok=True)
    ratio=max(1,round(fps));args=[vlc,'--intf=dummy','--no-one-instance','--no-audio','--no-video-title-show','--video-filter=scene',f'--scene-path={temp}','--scene-prefix=frame','--scene-format=png',f'--scene-ratio={ratio}','--play-and-exit',str(path)]
    try:
        proc=subprocess.run(args,capture_output=True,text=True,timeout=120)
    except subprocess.TimeoutExpired:
        return [{'timestamp_seconds':t,'status':'error','reason':'VLC frame extraction timed out'} for t in timestamps_seconds]
    frames=sorted(temp.glob('frame*.png'));result=[]
    for t in timestamps_seconds:
        nearest=min(frames,key=lambda f:abs((max(0,int(re.search(r'(\d+)\.png$',f.name).group(1))-1)/fps)-t)) if frames else None
        if nearest:
            idx=int(re.search(r'(\d+)\.png$',nearest.name).group(1));measured=max(0,(idx-1)/fps)
            result.append({'timestamp_seconds':t,'measured_timestamp_seconds':round(measured,3),'status':'extracted','path':str(nearest),'metadata_status':info['metadata_status']})
        else:result.append({'timestamp_seconds':t,'status':'error','reason':proc.stderr[-300:] or 'VLC produced no frames'})
    return result
