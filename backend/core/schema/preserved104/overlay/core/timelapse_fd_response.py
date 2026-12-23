"""One admitted inode, bounded ASGI delivery, and unconditional descriptor cleanup."""
import asyncio,os,time,threading
from concurrent.futures import ThreadPoolExecutor
from fastapi import HTTPException
from starlette.responses import Response

REMOTE_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix='archive-chunk')
REMOTE_SLOTS = threading.BoundedSemaphore(8)
LIMIT=(1<<63)-1

def admitted_range(value,size):
    if value is None:return 0,size-1,200
    def refuse():raise HTTPException(416,'Invalid byte range',headers={'Content-Range':f'bytes */{size}'})
    if not isinstance(value,str) or len(value)>256 or not value.isascii() or not value.startswith('bytes=') or ',' in value:refuse()
    parts=value[6:].split('-')
    if len(parts)!=2:refuse()
    a,b=parts
    for part in parts:
        if part and (not part.isdigit() or len(part)>20 or int(part)>LIMIT):refuse()
    if not a:
        if not b or int(b)==0 or size==0:refuse()
        start=max(0,size-int(b));end=size-1
    else:
        start=int(a);end=min(int(b),size-1) if b else size-1
        if start>=size or end<start:refuse()
    return start,end,206

class AdmittedFDResponse(Response):
    def __init__(self,fd,*,size,range_header=None,head=False,filename=None,authorize=None,remote=None):
        self.fd=fd
        self.authorize=authorize
        try:
            self.remote=remote is not None
            self.original=remote or os.fstat(fd);self.start,self.end,code=admitted_range(range_header,size)
            self.head=head;self.deadline=time.monotonic()+300
            headers={'Accept-Ranges':'bytes','Content-Length':str(max(0,self.end-self.start+1))}
            if code==206:headers['Content-Range']=f'bytes {self.start}-{self.end}/{size}'
            if filename:headers['Content-Disposition']=f'attachment; filename="{filename}"'
            super().__init__(content=b'',status_code=code,headers=headers,media_type='video/mp4')
        except BaseException:self.close();raise
    def close(self):
        fd,self.fd=self.fd,None
        if fd is not None:os.close(fd)
    def _chunk(self,fd,size,position):
        keys=('st_dev','st_ino','st_size','st_mtime_ns')
        if self.remote:keys+=('st_ctime_ns',)
        now=os.fstat(fd)
        if any(getattr(now,k)!=getattr(self.original,k) for k in keys):raise RuntimeError('Admitted media changed')
        chunk=os.pread(fd,size,position)
        if not chunk:raise RuntimeError('Admitted media truncated')
        after=os.fstat(fd)
        if any(getattr(after,k)!=getattr(self.original,k) for k in keys):raise RuntimeError('Admitted media changed')
        return chunk
    async def __call__(self,scope,receive,send):
        started = asyncio.Event()
        async def send_bounded(message):
            remaining=self.deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('Media lease expired')
            await asyncio.wait_for(send(message),min(30,remaining))
        async def deliver():
            if self.authorize is not None:
                from core.license_lock import LicenseLockError
                from starlette.responses import JSONResponse
                try:
                    await asyncio.to_thread(self.authorize)
                except LicenseLockError as exc:
                    await JSONResponse(status_code=exc.status_code, content={'detail': exc.detail},
                                       headers=exc.headers)(scope, receive, send_bounded)
                    return
            await send_bounded({'type':'http.response.start','status':self.status_code,'headers':self.raw_headers})
            started.set()
            position=self.start;left=max(0,self.end-self.start+1)
            while left and not self.head:
                size=min(left,1<<20)
                if self.remote:
                    # Give the thread its own descriptor so cancellation cannot reuse the fd.
                    fd=os.dup(self.fd)
                    def read_remote(fd=fd, size=size, position=position):
                        try:return self._chunk(fd,size,position)
                        finally:os.close(fd)
                    if not REMOTE_SLOTS.acquire(blocking=False):
                        os.close(fd)
                        raise TimeoutError('Archive busy')
                    try:
                        pending = REMOTE_POOL.submit(read_remote)
                    except BaseException:
                        REMOTE_SLOTS.release()
                        os.close(fd)
                        raise
                    pending.add_done_callback(lambda _: REMOTE_SLOTS.release())
                    chunk=await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(pending)),15)
                else:
                    chunk=self._chunk(self.fd,size,position)
                position+=len(chunk);left-=len(chunk)
                await send_bounded({'type':'http.response.body','body':chunk,'more_body':True})
            await send_bounded({'type':'http.response.body','body':b'','more_body':False})
        async def disconnected():
            while True:
                if (await receive())['type']=='http.disconnect':return
        async def revalidate():
            await started.wait()
            while True:
                await asyncio.sleep(1)
                await asyncio.to_thread(self.authorize)
        tasks=[]
        try:
            tasks=[asyncio.create_task(deliver()),asyncio.create_task(disconnected())]
            if self.authorize is not None:tasks.append(asyncio.create_task(revalidate()))
            done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            for task in done:task.result()
        finally:
            for task in tasks:
                if not task.done():task.cancel()
            if tasks:await asyncio.gather(*tasks,return_exceptions=True)
            self.close()
