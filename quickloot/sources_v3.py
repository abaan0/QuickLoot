"""Public preview adapter and bounded, safe image downloads/OCR."""
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit
import re
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor, as_completed
import subprocess
import shutil
import tempfile
import time
import io
from PIL import Image
from pathlib import Path
from .market import timestamp

PHOTO = re.compile(r"background-image\s*:\s*url\(\s*(?:'([^']+)'|\"([^\"]+)\"|([^\s)]+))\s*\)", re.I)

@dataclass(frozen=True)
class Post:
    id: str
    source: str
    text: str
    published: datetime | None
    url: str
    offer: str = ''
    images: tuple = ()


def safe_link(url):
    try:
        p=urlsplit(url)
        return bool(p.scheme in ('https','http') and p.hostname and not p.username and not p.password and not any(c.isspace() for c in url) and len(url)<=1500)
    except ValueError: return False


def image_host(url):
    try:
        p=urlsplit(url)
        host=p.hostname or ''
        return p.scheme=='https' and not p.username and not p.password and p.port in (None,443) and (host in ('telegram-cdn.org','cdn-telegram.org','telesco.pe') or host.endswith(('.telegram-cdn.org','.cdn-telegram.org','.telesco.pe')))
    except ValueError: return False


def parse_preview(html, channel):
    soup=BeautifulSoup(html,'html.parser')
    posts=[]
    for node in soup.select('.tgme_widget_message[data-post]'):
        ident=node.get('data-post','')
        if not re.fullmatch(r'[A-Za-z0-9_]+/\d+',ident) or ident.split('/')[0].casefold()!=channel.casefold(): continue
        textnode=node.select_one('.tgme_widget_message_text')
        text=''; offer=''
        if textnode:
            for extra in textnode.select('.tgme_widget_message_reply'): extra.decompose()
            text='\n'.join(textnode.stripped_strings)
            for a in textnode.select('a[href]'):
                link=a.get('href','')
                if safe_link(link) and (urlsplit(link).hostname or '').casefold().removeprefix('www.') not in ('t.me','telegram.me','telegram.org','telegram.dog'):
                    offer=link; break
        images=[]
        for item in node.select('.tgme_widget_message_photo_wrap'):
            if item.find_parent(class_='tgme_widget_message_reply'): continue
            match=PHOTO.search(str(item.get('style','')))
            urls=[next(v for v in match.groups() if v is not None)] if match else []
            urls += [im.get('src','') for im in item.select('img[src]')]
            for url in urls:
                if url.startswith('//'): url='https:'+url
                if image_host(url) and url not in images: images.append(url); break
        if not text and not images: continue
        date=node.select_one('.tgme_widget_message_date time[datetime]')
        posts.append(Post(ident,channel,text,timestamp(date.get('datetime')) if date else None,'https://t.me/'+ident,offer,tuple(images[:5])))
    return posts


def fetch_channel(channel):
    if not re.fullmatch(r'[A-Za-z0-9_]+',channel): raise ValueError('Invalid channel')
    with requests.Session() as client:
        client.mount('https://',HTTPAdapter(max_retries=Retry(total=1,connect=1,read=1,status=1,backoff_factor=.3,status_forcelist=(500,502,503,504),allowed_methods=frozenset({'GET'}),respect_retry_after_header=False)))
        with client.get('https://t.me/s/'+channel,headers={'User-Agent':'Mozilla/5.0 (compatible; QuickLoot/3.0)','Cache-Control':'no-cache'},timeout=(4,8),allow_redirects=False,stream=True) as r:
            if r.status_code!=200: raise ValueError('Preview unavailable')
            data=bytearray(); deadline=time.monotonic()+15
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                if len(data)>3_000_000 or time.monotonic()>deadline: raise ValueError('Preview too large or slow')
            posts=parse_preview(data.decode('utf-8',errors='replace'),channel)
    if not posts: raise ValueError('Preview contained no readable posts')
    return posts


def collect(channels, workers=4, fetch=fetch_channel):
    results={}; errors={}
    if not channels: return results,errors
    with ThreadPoolExecutor(max_workers=min(workers,len(channels))) as pool:
        futures={pool.submit(fetch,c):c for c in channels}
        for f in as_completed(futures):
            c=futures[f]
            try: results[c]=f.result()
            except (requests.RequestException, ValueError, RuntimeError): errors[c]='fetch_failed'
    return results,errors


def download_image(url, limit=5*1024*1024):
    if not image_host(url): return None
    try:
        with requests.get(url,timeout=(3,6),stream=True,allow_redirects=False) as r:
            if r.status_code!=200: return None
            mime=r.headers.get('Content-Type','').split(';')[0].lower()
            if mime not in ('image/jpeg','image/png','image/webp'): return None
            length=r.headers.get('Content-Length')
            if length and int(length)>limit: return None
            data=bytearray(); deadline=time.monotonic()+12
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                if time.monotonic()>deadline or len(data)>limit: return None
            valid=(mime=='image/jpeg' and data[:3]==b'\xff\xd8\xff') or (mime=='image/png' and data[:8]==b'\x89PNG\r\n\x1a\n') or (mime=='image/webp' and data[:4]==b'RIFF' and data[8:12]==b'WEBP')
            if not valid: return None
            # Verify real dimensions and encoding before OCR or upload. Re-encode
            # WebP (Telegram photo handling varies), strip metadata on conversion.
            with Image.open(io.BytesIO(data)) as im:
                w,h=im.size
                if w<1 or h<1 or w*h>12_000_000 or max(w,h)>6000: return None
                im.verify()
            if mime=='image/webp':
                with Image.open(io.BytesIO(data)) as im:
                    out=io.BytesIO(); im.convert('RGB').save(out,'JPEG',quality=94)
                data=out.getvalue(); mime='image/jpeg'
                if len(data)>limit: return None
            return bytes(data),mime
    except (requests.RequestException,ValueError,OSError,Image.DecompressionBombError): return None


def ocr(image):
    if image is None or not shutil.which('tesseract'): return ''
    data,mime=image
    suffix={'image/jpeg':'.jpg','image/png':'.png','image/webp':'.webp'}[mime]
    try:
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/('photo'+suffix); path.write_bytes(data)
            result=subprocess.run(['tesseract',str(path),'stdout','-l','eng','--psm','11'],capture_output=True,timeout=7,check=False)
            return result.stdout.decode('utf-8',errors='replace')[:3000] if result.returncode==0 else ''
    except (OSError,subprocess.TimeoutExpired): return ''
