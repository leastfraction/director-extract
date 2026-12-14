#!/usr/bin/env python3
"""Director media recovery, Python 3.9+. Pillow enables image decoding.
Read-only input; each run creates a separate output directory.
Format notes: old-file-viewer.bobpritchett.com/docs/director-dir-format
and director-later-format; ScummVM engines/director/{archive,images,cast}.cpp
and castmember/bitmap.cpp. Independent Python implementation.
"""
import argparse
import collections
import io
import json
import re
import struct
import sys
import wave
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

EXTS = {'.dir', '.dxr', '.cst', '.cxt', '.dcr', '.cct'}
MAX_PIXELS = 32_000_000


def num(data, pos, fmt='I', endian='>'):
    return struct.unpack_from(endian + fmt, data, pos)[0]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def safe(s):
    return re.sub(r'[^A-Za-z0-9_-]+', '_', s).strip('_')[:80] or 'resource'


class Archive:
    def __init__(self, data):
        self.data = data
        self.warnings = []
        require(len(data) >= 12, 'Truncated file')
        require(data[:4] in (b'RIFX', b'XFIR', b'RIFF'), 'Not a supported RIFF-family Director file')
        self.rev = data[:4] == b'XFIR'
        self.e = '>' if data[:4] == b'RIFX' else '<'
        self.form = self.tag(data[8:12])
        self.end = min(len(data), num(data, 4, endian=self.e) + 8)
        require(self.end >= 12, 'Invalid container length')
        require(self.form not in ('FGDM', 'FGDC'), 'Compressed Afterburner container; convert with ProjectorRays first')
        self.chunks = {}
        self.parents = collections.defaultdict(list)
        self.children = collections.defaultdict(list)
        self.mapped = False
        # Prefer authoritative map: sequential walks can miss gaps or stale chunks.
        try:
            tag, im = self.chunk(12)
            require(tag == 'imap', 'No initial imap')
            off = num(im, 4, endian=self.e)
            tag, mm = self.chunk(off)
            require(tag == 'mmap', 'No mmap at imap offset')
            h, stride, total, used = struct.unpack_from(self.e+'HHII', mm)
            require(12 <= h <= len(mm) and stride >= 12, 'Invalid mmap layout')
            count = min(total, (len(mm)-h)//stride)
            for i in range(count):
                p = h+i*stride
                t = self.tag(mm[p:p+4])
                size, off = struct.unpack_from(self.e+'II', mm, p+4)
                if t in ('free','junk','RIFX','RIFF','XFIR') or off < 12:
                    continue
                try:
                    actual, body = self.chunk(off)
                    require(actual == t and len(body) == size, 'Tag/size mismatch')
                    self.chunks[i] = (t, off, body)
                except (ValueError, struct.error) as exc:
                    self.warnings.append(f'mmap resource {i}: {exc}')
            require(bool(self.chunks), 'No valid mapped resources')
            self.mapped = True
        except (ValueError, struct.error) as exc:
            self.warnings.append(f'Map unavailable ({exc}); sequential chunk recovery, no reliable ownership')
            self.chunks.clear()
            p, i = 12, 0
            while p+8 <= self.end:
                try:
                    t, body = self.chunk(p)
                except (ValueError, struct.error) as err:
                    self.warnings.append(f'Walk stopped at {p:#x}: {err}')
                    break
                self.chunks[i] = (t,p,body)
                p += 8 + len(body) + (len(body)&1)
                i += 1
        require(bool(self.chunks), 'No readable chunks')
        if self.mapped:
            for _, (t,_,b) in self.chunks.items():
                if t != 'KEY*': continue
                try:
                    h,s,total,used = struct.unpack_from(self.e+'HHII', b)
                    require(h >= 12 and s >= 12, 'Invalid KEY* layout')
                    for p in range(h, min(len(b)-s+1, h+total*s), s):
                        child,parent = struct.unpack_from(self.e+'II', b,p)
                        if child in self.chunks and self.tag(b[p+8:p+12]) == self.chunks[child][0]:
                            if parent not in self.parents[child]:
                                self.parents[child].append(parent)
                                self.children[parent].append(child)
                except (ValueError, struct.error) as exc:
                    self.warnings.append(f'KEY*: {exc}')
        self.version = None
        self.body_e = '>'
        self.cast_start = 1
        self.default_palette = 0
        for _, (t,_,b) in self.chunks.items():
            if t not in ('VWCF','DRCF') or len(b)<38: continue
            for e in dict.fromkeys(['>',self.e]):
                v = num(b,36,'H',e)
                if 0x400 <= v <= 0x900 and 36 <= num(b,0,'H',e) <= len(b):
                    self.version, self.body_e = v,e
                    self.cast_start = num(b,12,'H',e)
                    po = 70 if v < 0x4b1 else 78
                    if len(b)>=po+2: self.default_palette = num(b,po,'h',e)
                    break
            if self.version is not None: break
        self.slots = collections.defaultdict(list)
        if self.mapped:
            for i,(t,_,b) in self.chunks.items():
                if t != 'CAS*': continue
                for p in range(0,len(b)-3,4):
                    rid = num(b,p,endian=self.e)
                    if rid in self.chunks and self.chunks[rid][0]=='CASt':
                        self.slots[rid].append((i,self.cast_start+p//4))

    def tag(self, b):
        return (b[::-1] if self.rev else b).decode('latin1')

    def chunk(self,p):
        require(0 <= p <= self.end-8,'Chunk offset outside container')
        size = num(self.data,p+4,endian=self.e)
        require(p+8+size <= self.end,'Truncated chunk')
        return self.tag(self.data[p:p+4]), self.data[p+8:p+8+size]

    def related(self,rid,tag):
        return [c for parent in self.parents[rid] if self.chunks.get(parent,('',))[0]=='CASt'
                for c in self.children[parent] if self.chunks[c][0]==tag]


def cast_data(b, version, e):
    if version is None:
        # Detect only the unambiguous later header; assume D6+ metadata layout.
        later = len(b)>=12 and 1<=num(b,0,endian=e)<=30
        version = 0x4c2 if later else 0x45d
    if version < 0x4b1:
        n, m = struct.unpack_from(e+'HI',b)
        require(n>=2 and 6+n+m<=len(b),'Invalid D4 cast record')
        return b[6], b[8:6+n], b[6+n:6+n+m], version
    t,m,n = struct.unpack_from(e+'III',b)
    require(12+m+n<=len(b),'Invalid later cast record')
    return t,b[12+m:12+m+n],b[12:12+m],version


def unpack_runs(b, expected):
    require(0 < expected <= MAX_PIXELS*4, 'Excessive bitmap size')
    if len(b)==expected: return b,False
    out=bytearray(); p=0
    while p<len(b) and len(out)<expected:
        n=b[p]; p+=1
        if n<128:
            count=n+1
            require(p+count<=len(b),'Truncated bitmap literal')
            out.extend(b[p:p+count]); p+=count
        else:
            require(p<len(b),'Truncated bitmap repeat')
            out.extend(bytes([b[p]])*(257-n)); p+=1
        require(len(out)<=expected,'Bitmap run exceeds image size')
    require(len(out)==expected,'Bitmap decoded length mismatch')
    require(p==len(b) or (p==len(b)-1 and b[p]==0),'Unexpected trailing bitmap bytes')
    return bytes(out),True


def bitmap_info(b,version,e):
    pitch=num(b,0,'H',e)
    top,left,bottom,right=struct.unpack_from(e+'hhhh',b,2)
    w,h=right-left,bottom-top
    require(0<w and 0<h and w*h<=MAX_PIXELS,'Invalid bitmap dimensions')
    depth=1; pal=0; lib=-1
    if version<0x4c2:
        pitch &= 0xfff
        if len(b)>=26:
            depth=b[23] or 1
            if version<0x4b1: pal=num(b,24,'h',e)
            elif len(b)>=28: lib,pal=struct.unpack_from(e+'hh',b,24)
    else:
        color=bool(pitch & 0x8000); pitch &= 0x3fff
        if color:
            depth=b[23]
            lib,pal=struct.unpack_from(e+'hh',b,24)
    require(depth in (1,2,4,8,16,32),'Unsupported bitmap depth')
    require(pitch >= (w*depth+7)//8,'Bitmap pitch too small')
    return w,h,depth,pitch,pal,lib


def mac_system_palette(depth):
    # Classic Macintosh system palette: 6x6x6 cube (without black),
    # ten additional shades each of red, green, blue, and gray, then black.
    if depth == 8:
        levels = range(255, -1, -51)
        colors = [(r,g,b) for r in levels for g in levels for b in levels if r or g or b]
        extra = [v for v in range(238,0,-17) if v % 51]
        colors.extend((v,0,0) for v in extra)
        colors.extend((0,v,0) for v in extra)
        colors.extend((0,0,v) for v in extra)
        colors.extend((v,v,v) for v in extra)
        return colors + [(0,0,0)]
    if depth == 4:
        values = 'ffffff bababa ffff00 8a8a8a 9aceff 9a6531 009a00 9ace00 ce00ce 9a009a ff0031 ff9a31 0000ef 00ffce 656565 000000'.split()
        return [tuple(bytes.fromhex(v)) for v in values]
    return None


def palette_bytes(b):
    require(0<len(b)<=1536 and len(b)%6==0,'Unsupported CLUT layout')
    return [tuple(b[p+j] for j in (0,2,4)) for p in range(0,len(b),6)]


def bitmap(raw, info, palette=None, alpha=None, alpha32=False):
    require(Image is not None,'Install Pillow to decode bitmaps')
    w,h,d,pitch,_,_=info
    b, compressed=unpack_runs(raw,pitch*h)
    if d<=8:
        idx=bytearray()
        for y in range(h):
            row=b[y*pitch:(y+1)*pitch]
            if d==8: idx.extend(row[:w]); continue
            for x in range(w):
                idx.append((row[x*d//8]>>(8-d-(x*d%8)))&((1<<d)-1))
        im=Image.frombytes('P',(w,h),bytes(idx))
        if palette is None or d==1:
            palette=[(255-i*255//((1<<d)-1),)*3 for i in range(1<<d)]
        flat=[v for c in palette for v in c]
        im.putpalette((flat+[0]*768)[:768])
    else:
        out=bytearray(); n=d//8
        for y in range(h):
            row=b[y*pitch:(y+1)*pitch]
            plane=pitch//n
            for x in range(w):
                v=bytes(row[k*plane+x] for k in range(n)) if compressed else row[x*n:x*n+n]
                if d==16:
                    z=int.from_bytes(v,'big')
                    out.extend(((z>>10&31)*255//31,(z>>5&31)*255//31,(z&31)*255//31))
                else: out.extend((v[1],v[2],v[3],v[0] if alpha32 else 255))
        im=Image.frombytes('RGB' if d==16 else 'RGBA',(w,h),bytes(out))
    if alpha is not None:
        a,_=unpack_runs(alpha,w*h)
        im=im.convert('RGBA'); im.putalpha(Image.frombytes('L',(w,h),a))
    return im


def mac_sound(b):
    # Classic Macintosh Sound Manager format 1 or 2, offset-based PCM command.
    fmt=num(b,0,'H')
    if fmt==1: p=4+6*num(b,2,'H')
    elif fmt==2: p=4
    else: raise ValueError('Unsupported snd resource format')
    count=num(b,p,'H'); p+=2
    require(p+8*count<=len(b),'Truncated sound command list')
    for i in range(count):
        cmd,_,off=struct.unpack_from('>HHI',b,p+i*8)
        if cmd not in (0x8050,0x8051): continue
        require(off+22<=len(b),'Truncated sound header')
        pointer,n,rate,loop_start,loop_end=struct.unpack_from('>IIIII',b,off)
        require(pointer==0,'External sound sample pointer')
        rate=round(rate/65536); enc=b[off+20]
        if enc==0: channels,width,frames,start=1,1,n,off+22
        elif enc==255:
            channels=n; frames=num(b,off+22); width=num(b,off+48,'H')//8; start=off+64
            require(num(b,off+48,'H') in (8,16),'Unsupported extended PCM depth')
        else: continue
        require(1<=channels<=8 and 1000<=rate<=192000 and frames>0,'Invalid PCM parameters')
        end=start+frames*channels*width
        require(end<=len(b),'Truncated PCM samples')
        pcm=b[start:end]
        if width==2:
            swapped=bytearray(pcm); swapped[::2]=pcm[1::2]; swapped[1::2]=pcm[::2]; pcm=bytes(swapped)
        return pcm,channels,width,rate,{'loop_start':loop_start,'loop_end':loop_end}
    raise ValueError('No supported offset-based PCM command')


def write_wav(path,pcm,channels,width,rate):
    with wave.open(str(path),'wb') as f:
        f.setnchannels(channels); f.setsampwidth(width); f.setframerate(rate); f.writeframes(pcm)


def embedded(b):
    """Find bounded common file streams inside a resource, not across the archive."""
    # JPEG and GIF validated by Pillow if available; PNG bounded by IEND.
    for sig,ext in [(b'\xff\xd8\xff','jpg'),(b'\x89PNG\r\n\x1a\n','png'),(b'GIF87a','gif'),(b'GIF89a','gif'),(b'RIFF','riff'),(b'FORM','form'),(b'FWS','swf'),(b'CWS','swf'),(b'ZWS','swf'),(b'BM','bmp')]:
        p=0
        while True:
            p=b.find(sig,p)
            if p<0: break
            start=p; p+=len(sig); actual=ext
            if ext=='bmp' and (start+14>len(b) or num(b,start+2,endian='<')>len(b)-start or num(b,start+10,endian='<')<14): continue
            tail=b[start:]
            try:
                if ext=='jpg':
                    q=tail.find(b'\xff\xd9',3); require(q>=0,'No JPEG end'); size=q+2
                elif ext=='png':
                    q=8
                    while q+12<=len(tail):
                        n=num(tail,q); t=tail[q+4:q+8]; q+=12+n
                        require(q<=len(tail),'Truncated PNG')
                        if t==b'IEND': break
                    else: continue
                    size=q
                elif ext=='gif':
                    # Parse GIF block structure to avoid treating payload 0x3b as terminator.
                    require(len(tail)>=13,'Truncated GIF'); q=13
                    if tail[10]&128: q+=3*(2**((tail[10]&7)+1))
                    while q<len(tail):
                        marker=tail[q]; q+=1
                        if marker==0x3b: break
                        if marker==0x21: q+=1
                        elif marker==0x2c:
                            flags=tail[q+8]; q+=9
                            if flags&128: q+=3*(2**((flags&7)+1))
                            q+=1
                        else: raise ValueError('Invalid GIF block')
                        while True:
                            n=tail[q]; q+=1
                            if not n: break
                            q+=n
                    else: continue
                    size=q
                elif ext in ('riff','form'):
                    actual={b'WAVE':'wav',b'AVI ':'avi',b'WEBP':'webp',b'AIFF':'aiff',b'AIFC':'aifc'}.get(tail[8:12])
                    require(actual is not None,'Not media'); size=num(tail,4,endian='<' if ext=='riff' else '>')+8
                elif ext=='swf':
                    require(1<=tail[3]<=50,'Invalid SWF version'); size=num(tail,4,endian='<')
                    if sig!=b'FWS':
                        # Compressed SWF has an expanded size field. Keep only whole-resource streams.
                        require(start==0,'Wrapped compressed SWF not bounded'); size=len(tail)
                else: size=num(tail,2,endian='<'); require(num(tail,10,endian='<')>=14,'Invalid BMP')
                require(8<=size<=len(tail),'Invalid embedded media length')
                payload=tail[:size]
                if actual in ('jpg','png','gif','bmp','webp'):
                    if Image is None: continue
                    with Image.open(io.BytesIO(payload)) as im:
                        require(im.width*im.height<=MAX_PIXELS,'Oversized image'); im.verify()
                yield start,actual,payload
                p=start+size
            except Exception:
                # Pillow decoder failures and malformed signatures are not fatal.
                continue


def fresh_dir(path):
    for i in range(10000):
        candidate=path if i==0 else path.with_name(path.name+f'_{i}')
        try: candidate.mkdir(parents=True,exist_ok=False); return candidate
        except FileExistsError: continue
    raise OSError('Too many existing output directories')


def extract(src, base, args):
    ar=Archive(src.read_bytes())
    override=palette_bytes(args.palette.read_bytes()) if args.palette else None
    out=fresh_dir(base)
    records=[]; members={}; palettes={}
    for rid,(t,off,b) in ar.chunks.items():
        if t=='CASt':
            try:
                typ,specific,meta,v=cast_data(b,ar.version,ar.body_e)
                members[rid]=(typ,specific,v)
            except (ValueError,struct.error) as exc: ar.warnings.append(f'Cast {rid}: {exc}')
        if t=='CLUT':
            try: palettes[rid]=palette_bytes(b)
            except ValueError: pass
    def save(folder,name,data):
        p=out/folder/name; p.parent.mkdir(exist_ok=True); p.write_bytes(data); return p.relative_to(out).as_posix()
    def siblings(rid,t): return ar.related(rid,t)
    for rid,(t,off,b) in ar.chunks.items():
        owners=[p for p in ar.parents[rid] if p in members]
        label=f'{rid:05d}_{safe(t)}'; r={'id':rid,'tag':t,'offset':off,'size':len(b),'parents':ar.parents[rid], 'cast_slots':[s for p in owners for s in ar.slots[p]], 'outputs':[], 'notes':[]}
        records.append(r)
        # Keep every mapped payload by default, even if conversion succeeds.
        if not args.no_raw: r['outputs'].append(save('raw',label+'.bin',b))
        try:
            found=list(embedded(b)) if t in ('ediM','XMED','MooV','PICT','snd ','SND ','DIB ','BITD','File','JPEG','GIF ','PNG ','WAVE','SWF ') else []
            for pos,ext,payload in found:
                folder='images' if ext in ('jpg','png','gif','bmp','webp') else 'media'
                r['outputs'].append(save(folder,f'{label}_{pos:06x}.{ext}',payload))
            if t=='BITD' and not any(ext in ('jpg','png','gif','bmp','webp') for _,ext,_ in found):
                require(owners and members[owners[0]][0]==1,'Bitmap cast metadata missing')
                typ,specific,v=members[owners[0]]
                require(v<0x781,'Director 11+ native bitmap layout not implemented')
                if ar.version is None: r['notes'].append('No movie version found; bitmap metadata layout inferred')
                info=bitmap_info(specific,v,ar.body_e)
                w,h,d,pitch,pal,lib=info
                r['bitmap']={'width':w,'height':h,'depth':d,'pitch':pitch,'palette':pal,'palette_library':lib}
                palette=None
                if 1<d<=8:
                    direct=siblings(rid,'CLUT')
                    if direct: palette=palettes.get(direct[0])
                    if palette is None:
                        target=pal or ar.default_palette
                        owner_tables={a for a,_ in ar.slots[owners[0]]}
                        if target>0 and lib in (-1,0):
                            matches=[p for p,slots in ar.slots.items() if any(n==target and a in owner_tables for a,n in slots)]
                            ids=[c for p in matches for c in ar.children[p] if c in palettes]
                            if len(ids)==1: palette=palettes[ids[0]]
                    if palette is None and (pal or ar.default_palette)==0 and d in (4,8):
                        palette=mac_system_palette(d); r['notes'].append('Classic Macintosh system palette assumed from zero palette reference; movie-time palette changes not reconstructed')
                    if override is not None:
                        palette=override; r['notes'].append('User-supplied CLUT palette')
                    if palette is None or len(palette)<(1<<d):
                        palette=None; r['notes'].append('Original palette not resolved; grayscale preview, NOT original colors')
                al=siblings(rid,'ALFA'); alpha=ar.chunks[al[0]][2] if len(al)==1 else None
                im=bitmap(b,info,palette,alpha,args.alpha32)
                if d==32 and alpha is None: r['notes'].append('Embedded alpha '+('forced on' if args.alpha32 else 'ignored; Director can use ink/matte instead'))
                path=out/'images'/f'{label}.png'; path.parent.mkdir(exist_ok=True); im.save(path); r['outputs'].append(path.relative_to(out).as_posix())
            elif t=='DIB ' and not found:
                require(Image is not None,'Install Pillow to decode DIB')
                require(len(b)>=40 and num(b,0,endian='<')==40,'Unsupported DIB header')
                d=num(b,14,'H','<'); colors=num(b,32,endian='<') or ((1<<d) if d<=8 else 0)
                require(d in (1,4,8,16,24,32),'Unsupported DIB depth')
                require(num(b,16,endian='<')==0,'Only uncompressed standard DIB supported')
                offset=40+4*colors
                require(offset<len(b),'DIB palette/pixels missing')
                bmp=b'BM'+struct.pack('<IHHI',len(b)+14,0,0,offset+14)+b
                with Image.open(io.BytesIO(bmp)) as im:
                    require(im.width*im.height<=MAX_PIXELS,'Oversized DIB'); path=out/'images'/f'{label}.png'; path.parent.mkdir(exist_ok=True); im.save(path)
                r['outputs'].append(path.relative_to(out).as_posix()); r['notes'].append('Standard DIB interpretation; legacy Director palettes may differ')
            elif t.lower()=='snd ' and not found:
                pcm,ch,sw,rate,loops=mac_sound(b)
                path=out/'audio'/f'{label}.wav'; path.parent.mkdir(exist_ok=True); write_wav(path,pcm,ch,sw,rate); r['outputs'].append(path.relative_to(out).as_posix()); r['audio']={'channels':ch,'bits':sw*8,'rate':rate,**loops}
            elif t=='STXT':
                h,n,s=struct.unpack_from(ar.body_e+'III',b)
                require(12<=h and h+n<=len(b),'Invalid text resource')
                text=b[h:h+n].decode(args.encoding,errors='replace').replace('\r\n','\n').replace('\r','\n')
                r['outputs'].append(save('text',label+'.txt',text.encode('utf-8')))
            elif t=='CLUT' and rid in palettes:
                r['outputs'].append(save('palettes',label+'.gpl',('GIMP Palette\nName: '+label+'\n'+''.join(f'{a:3} {g:3} {c:3}\n' for a,g,c in palettes[rid])).encode()))
            elif t=='sndS':
                headers=siblings(rid,'sndH')
                require(len(headers)==1,'No unique paired sndH resource')
                header=ar.chunks[headers[0]][2]
                require(len(header)==100,'Unsupported sndH header variant')
                vals=struct.unpack('>25I',header)
                rate,depth,sw,ch=vals[11],vals[17],vals[18],vals[19]
                require(depth in (8,16) and sw==depth//8 and 1<=ch<=8 and 1000<=rate<=192000,'Unsupported sndH PCM format')
                require(vals[1]==vals[8]==len(b) and vals[9]==vals[10] and vals[20]==sw*ch and vals[12]==rate*sw*ch and vals[9]*ch*sw==len(b),'Inconsistent sndH PCM sizes')
                pcm=b
                if sw==2:
                    swapped=bytearray(b); swapped[::2]=b[1::2]; swapped[1::2]=b[::2]; pcm=bytes(swapped)
                path=out/'audio'/f'{label}.wav'; path.parent.mkdir(exist_ok=True); write_wav(path,pcm,ch,sw,rate); r['outputs'].append(path.relative_to(out).as_posix())
                r['audio']={'channels':ch,'bits':depth,'rate':rate,'header_resource':headers[0]}
                r['notes'].append('100-byte sndH PCM variant; 16-bit input interpreted as big-endian')
            elif t=='sndH': r['notes'].append('Sound metadata; see paired sndS resource')
            elif t in ('MooV','PICT','ediM','XMED','ALFA','Lscr','SCVW') and not found: r['notes'].append('Native resource retained; no standalone conversion')
        except Exception as exc:
            r['notes'].append(str(exc))
        # Preserve failures even when --no-raw was requested for media.
        if args.no_raw and not r['outputs'] and (r['notes'] or t in ('BITD','sndS','sndH','ediM','XMED','MooV','PICT')):
            r['outputs'].append(save('raw',label+'.bin',b))
    report={'source':str(src.resolve()),'container':ar.form,'map_used':ar.mapped,'version_word':hex(ar.version) if ar.version else None,'warnings':ar.warnings,'resources':records}
    (out/'manifest.json').write_text(json.dumps(report,indent=2,ensure_ascii=True),encoding='utf-8')
    decoded=sum(1 for r in records for f in r['outputs'] if not f.startswith('raw/'))
    print(f'{src.name}: {len(records)} resources, {decoded} converted/carved files -> {out}')
    if ar.warnings: print(f'  {len(ar.warnings)} structural warnings; see manifest.json')
    return out


def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('inputs',nargs='+',type=Path,help='Director files or folders')
    parser.add_argument('-o','--output',type=Path,help='Parent directory for per-file extraction folders')
    parser.add_argument('-r','--recursive',action='store_true',help='Search subdirectories')
    parser.add_argument('--no-raw',action='store_true',help='Omit routine raw dumps; keep failed media resources')
    parser.add_argument('--alpha32',action='store_true',help='Force use of embedded 32-bit alpha (may be wrong for old files)')
    parser.add_argument('--palette',type=Path,help='Override indexed bitmap colors with a raw 16-bit RGB CLUT payload')
    parser.add_argument('--encoding',default='mac_roman',help='STXT text encoding, e.g. cp1252')
    args=parser.parse_args()
    import codecs
    try: codecs.lookup(args.encoding)
    except LookupError: parser.error('Unknown text encoding')
    sources=[]
    for path in args.inputs:
        if path.is_dir(): sources.extend(p for p in (path.rglob('*') if args.recursive else path.iterdir()) if p.is_file() and p.suffix.lower() in EXTS)
        else: sources.append(path)
    sources=list(dict.fromkeys(p.resolve() for p in sources))
    if not sources: parser.error('No input files found')
    if Image is None: print('Note: Pillow unavailable; image conversion disabled. Install with python -m pip install Pillow.',file=sys.stderr)
    failed=0
    for src in sources:
        try: extract(src,(args.output or src.parent)/(src.name+'_extracted'),args)
        except (OSError,ValueError,struct.error) as exc:
            print(f'{src}: {exc}',file=sys.stderr); failed+=1
    return 1 if failed else 0

if __name__=='__main__': sys.exit(main())
