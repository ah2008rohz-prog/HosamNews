"""Local read-only news relay, restricted to known publishers. Python 3 standard library."""
import http.server, urllib.request, urllib.parse, re, pathlib, threading, time, os
from collections import OrderedDict, deque
ROOT=pathlib.Path(__file__).resolve().parent
HOST='0.0.0.0'; PORT=int(os.environ.get('PORT','8080'))
CACHE=OrderedDict(); CACHE_LOCK=threading.Lock(); INFLIGHT=set(); RECENT=deque(); MAX_CACHE=48_000_000; CACHE_BYTES=0
SLOTS=threading.BoundedSemaphore(12)
RSS={'https://almamlakatv.com/rss.xml','https://www.almamlakatv.com/rss.xml','https://feeds.bbci.co.uk/arabic/rss.xml','https://www.aljazeera.net/aljazeerarss/a7c186be-1baa-4bd4-9d80-a84db769f779/73d0e1b4-532f-45ef-b135-bfdff8b8cab9','https://aljazeera.net/aljazeerarss/a7c186be-1baa-4bd4-9d80-a84db769f779/73d0e1b4-532f-45ef-b135-bfdff8b8cab9'}
IMAGE_HOSTS={'img.royanews.tv','royanews.tv','www.royanews.tv','ichef.bbci.co.uk','www.aljazeera.net','aljazeera.net','almamlakatv.com','www.almamlakatv.com'}
def allowed(url, image=False):
    try:
        p=urllib.parse.urlsplit(url)
        if p.scheme!='https' or p.username or p.password or p.port not in (None,443) or p.fragment:return False
        h=p.hostname; path=p.path
        if image:return h in IMAGE_HOSTS and bool(path and path!='/') and '/_next/image' not in path
        if url in RSS:return True
        if h in ('royanews.tv','www.royanews.tv'):
            return not p.query and bool(re.fullmatch(r'/section/(1|9|12|14|17|19|24)/?|/news/\d+(?:/[^?#]*)?/?|/latest-news/?',path))
        if h in ('almamlakatv.com','www.almamlakatv.com'):return bool(re.match(r'/(?:ar/)?news/[^/]+',path))
        if h in ('bbc.com','www.bbc.com','bbc.co.uk','www.bbc.co.uk'):return path.startswith('/arabic/') or path.startswith('/arabic-')
        if h in ('www.aljazeera.net','aljazeera.net'):return bool(re.match(r'/(?:news|politics|ebusiness|sport|tech|health|culture|science|lifestyle|misc|economy|medicine|where|encyclopedia|opinions)/',path))
        return False
    except ValueError:return False
class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self,image=False):self.image=image
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl,self.image):raise ValueError('Unexpected redirect')
        return super().redirect_request(req,fp,code,msg,headers,newurl)
OPENERS={i:urllib.request.build_opener(SafeRedirect(i)) for i in (False,True)}
class Handler(http.server.BaseHTTPRequestHandler):
    def reply(self,status,body,kind,cache='no-store'):
        self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control',cache);self.send_header('X-Content-Type-Options','nosniff');self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass
    def do_GET(self):
        if len(self.path)>4096:return self.reply(414,b'URL too long','text/plain')
        path=urllib.parse.urlsplit(self.path)
        if path.path=='/health':return self.reply(200,b'OK','text/plain')
        if path.path=='/robots.txt':return self.reply(200,b'User-agent: *\nAllow: /\nDisallow: /api/\n','text/plain')
        if path.path in ('/','/index.html'):return self.reply(200,(ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
        if path.path not in ('/api/source','/api/image'):return self.reply(404,b'Not found','text/plain')
        image=path.path=='/api/image';url=urllib.parse.parse_qs(path.query).get('url',[''])[0]
        if not allowed(url,image):return self.reply(400,b'Invalid source','text/plain')
        global CACHE_BYTES
        key=(image,url); now=time.monotonic()
        with CACHE_LOCK:
            hit=CACHE.get(key)
            if hit and hit[0]>now:
                CACHE.move_to_end(key)
            else:
                hit=None
            if not hit:
                while RECENT and now-RECENT[0]>60:RECENT.popleft()
                if key in INFLIGHT or len(RECENT)>=100 or not SLOTS.acquire(blocking=False):
                    return self.reply(429,b'Try again shortly','text/plain')
                RECENT.append(now);INFLIGHT.add(key)
        if hit:
            return self.reply(200,hit[1],hit[2],'public, max-age=1800' if image else 'no-store')
        try:
            headers={'User-Agent':'Mozilla/5.0 (compatible; HosamNewsReader/2.0)','Accept':'image/avif,image/webp,image/png,image/jpeg' if image else 'text/html,application/xhtml+xml,application/rss+xml,application/xml,text/xml','Accept-Language':'ar,en;q=0.5','Accept-Encoding':'identity'}
            if image:
                host=urllib.parse.urlsplit(url).hostname
                headers['Referer']='https://royanews.tv/' if host.endswith('royanews.tv') else 'https://'+host+'/'
            parts=urllib.parse.urlsplit(url); encoded=urllib.parse.urlunsplit((parts.scheme,parts.netloc,urllib.parse.quote(parts.path,safe='/%:@!$&\'()*+,;=-._~'),urllib.parse.quote(parts.query,safe='%=&?/:+;,@!$()*-._~'),''));req=urllib.request.Request(encoded,headers=headers)
            with OPENERS[image].open(req,timeout=10) as r:
                if not allowed(r.geturl(),image):raise ValueError('Invalid redirect')
                maxsize=8_000_000 if image else 6_000_000;raw=r.read(maxsize+1)
                if len(raw)>maxsize:raise ValueError('Response too large')
                kind=r.headers.get_content_type()
                if image:
                    if kind not in ('image/jpeg','image/png','image/webp','image/avif','image/gif'):raise ValueError('Not a supported image')
                else:raw=raw.decode(r.headers.get_content_charset() or 'utf-8',errors='replace').encode('utf-8');kind='text/plain; charset=utf-8'
            ttl=1800 if image else (30 if url in RSS or '/section/' in url or '/latest-news' in url else 900)
            with CACHE_LOCK:
                if key in CACHE:CACHE_BYTES-=len(CACHE.pop(key)[1])
                CACHE[key]=(time.monotonic()+ttl,raw,kind);CACHE_BYTES+=len(raw)
                while CACHE_BYTES>MAX_CACHE or len(CACHE)>350:CACHE_BYTES-=len(CACHE.popitem(last=False)[1][1])
            self.reply(200,raw,kind,'public, max-age=1800' if image else 'no-store')
        except Exception:self.reply(502,b'Source unavailable','text/plain; charset=utf-8')
        finally:
            with CACHE_LOCK:INFLIGHT.discard(key);SLOTS.release()
class Server(http.server.ThreadingHTTPServer):
    daemon_threads=True
    request_queue_size=64
    def get_request(self):
        sock,addr=super().get_request();sock.settimeout(20);return sock,addr
if __name__=='__main__':
    with Server((HOST,PORT),Handler) as server:
        print(f'Hosam News listening on {PORT}',flush=True)
        server.serve_forever()
