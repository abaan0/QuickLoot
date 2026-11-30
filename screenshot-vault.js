(() => {
'use strict';
const $=id=>document.getElementById(id), lockKey='orbit-vault-manually-locked-v1';
const MAX=10, maxBytes=2500000;
let slot=1, saved=new Map(), pending=[], busy=false, unlocked=false, ready=false, viewerImage=null;
const validRevision=r=>typeof r==='string'&&(r==='empty'||/^[a-f0-9]{64}$/.test(r));
function status(message,type='') {
  $('status').textContent=message; $('status').className=type;
  if($('viewer').open){$('viewerStatus').textContent=message;$('viewerStatus').className=type;}
}
function paint(){
  $('auth').hidden=unlocked;$('workspace').hidden=!unlocked;
  const gallery=$('gallery');gallery.replaceChildren();
  if(unlocked){
    for(const [index,image] of [...saved].sort((a,b)=>a[0]-b[0]))tile(image,index,false);
    pending.forEach((image,i)=>tile(image,i,true));
  }
  $('empty').hidden=gallery.childElementCount>0;
  $('meta').textContent=unlocked?`Slot ${slot} · ${saved.size} saved · ${pending.length} pending · ${MAX} maximum`:'';
  for(const b of document.querySelectorAll('[data-slot]')){b.disabled=busy||!unlocked;b.setAttribute('aria-pressed',String(Number(b.dataset.slot)===slot));}
  $('choose').disabled=busy||!unlocked||!ready||saved.size+pending.length>=MAX;
  $('upload').disabled=busy||!unlocked||!ready||!pending.length;
  $('reload').disabled=busy||!unlocked;$('discard').disabled=busy||!pending.length;
  $('lock').disabled=busy||!unlocked;$('unlock').disabled=busy;$('password').disabled=busy;
  if(!unlocked)closeViewer();
}
function working(v){busy=v;paint();}
function tile(image,index,isPending){
  const el=document.createElement('article');el.className='tile'+(isPending?' pending':'');
  const title=isPending?`Pending ${index+1}`:`Screenshot ${index}`;
  const img=document.createElement('img');img.src=image.data;img.alt=title;img.loading='lazy';img.onclick=()=>openImage(image,title);
  const heading=document.createElement('h3');heading.textContent=title;
  const meta=document.createElement('p');meta.textContent=image.name+' · '+Math.ceil(image.bytes/1000)+' KB'+(isPending?' · Not uploaded':'');
  const button=(label,fn,cls='')=>{const b=document.createElement('button');b.type='button';b.textContent=label;b.className=cls;b.disabled=busy;b.onclick=fn;return b;};
  const copy=button(isPending?'Copy pending '+(index+1):'Copy screenshot '+index,()=>copyImage(image,title),'primary copy');
  const actions=document.createElement('div');actions.className='actions';
  actions.append(button('Open',()=>openImage(image,title)),button('Share',()=>shareImage(image,title)),button('Download',()=>download(image)),button(isPending?'Discard':'Delete',()=>isPending?discardOne(image):remove(index,image),'danger'));
  el.append(img,heading,meta,copy,actions);$('gallery').append(el);
}
async function request(method,body=null,target=slot,index=1){
  let r;try{r=await fetch('/api/vault?kind=image&slot='+target+'&index='+index,{method,headers:{'X-Vault-Request':'1',...(body?{'Content-Type':'application/json'}:{})},...(body?{body:JSON.stringify(body)}:{}),cache:'no-store',credentials:'same-origin',signal:typeof AbortSignal.timeout==='function'?AbortSignal.timeout(40000):undefined});}catch{throw Error('Network or timeout error. Pending images retained; load latest before retrying.');}
  const d=await r.json().catch(()=>null);if(!r.ok||!d){const e=Error(d?.error||'Request failed ('+r.status+').');e.status=r.status;throw e;}return d;
}
function fail(e){if(e.status===401){unlocked=false;status('Session expired. Unlock again; pending images are retained in this tab.','bad');}else status(e.message||'Request failed. Pending images retained.','bad');}
async function fetchSlot(target){
  const list=await request('GET',null,target,'list');
  if(list.slot!==target||!Array.isArray(list.indices)||new Set(list.indices).size!==list.indices.length||list.indices.some(n=>!Number.isInteger(n)||n<1||n>MAX))throw Error('Unexpected image list. Previous slot retained.');
  const next=new Map();
  // Keep each image response below Vercel's request/response size limit.
  for(let offset=0;offset<list.indices.length;offset+=3){
    const group=list.indices.slice(offset,offset+3);
    const results=await Promise.all(group.map(index=>request('GET',null,target,index)));
    results.forEach((d,i)=>{if(d.slot!==target||d.index!==group[i]||!validRevision(d.revision)||!(d.image===null||(d.image&&typeof d.image.data==='string'&&/^data:image\/(png|jpeg|webp);base64,/.test(d.image.data)&&typeof d.image.name==='string'&&Number.isInteger(d.image.bytes))))throw Error('Unexpected image response. Previous slot retained.');if(d.image)next.set(d.index,{...d.image,revision:d.revision});});
  }return next;
}
async function load(target=slot){
  if(busy||!unlocked)return;
  const switching=target!==slot;
  if(switching&&pending.length&&!confirm('Discard pending screenshots if the other slot loads successfully?'))return;
  working(true);status('Loading slot '+target+'…');
  try{
    const next=await fetchSlot(target);closeViewer();
    if(switching)pending=[];
    else {
      // Resolve an upload whose response was lost without creating a duplicate.
      pending=pending.filter(p=>!(p.attempted&&next.get(p.attempted)?.uploadId===p.uploadId));
      for(const p of pending)p.attempted=null;
    }
    slot=target;saved=next;ready=true;status('Slot '+slot+' loaded. '+saved.size+' saved screenshot(s).','good');
  }catch(e){fail(e);}finally{working(false);}
}
async function login(password){
  if(!password||busy)return;working(true);
  try{const d=await request('POST',{action:'login',password});if(d.authenticated!==true)throw Error('Unexpected login response.');sessionStorage.removeItem(lockKey);unlocked=true;$('password').value='';ready=false;}
  catch(e){unlocked=false;status(e.message,'bad');}finally{working(false);}
  if(unlocked)await load();
}
async function start(){
  if(sessionStorage.getItem(lockKey)==='1'){status('Unlock to access screenshots.');paint();return;}
  working(true);let unauthorized=false;
  try{saved=await fetchSlot(slot);ready=true;unlocked=true;status('Slot '+slot+' loaded.','good');}
  catch(e){unauthorized=e.status===401;status(unauthorized?'Unlock to access screenshots.':e.message,unauthorized?'':'bad');}finally{working(false);}
  if(unauthorized&&sessionStorage.getItem('orbit-code-password-v1'))await login(sessionStorage.getItem('orbit-code-password-v1'));
}
async function select(files){
  if(!unlocked||busy||!ready)return;
  working(true);let added=0,skipped=0;
  try{for(const file of files){
    if(saved.size+pending.length>=MAX||!['image/png','image/jpeg','image/webp'].includes(file.type)||!file.size||file.size>maxBytes){skipped++;continue;}
    try{const data=await new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(r.result);r.onerror=()=>reject(Error('Read failed'));r.readAsDataURL(file);});const img=new Image();img.src=data;await img.decode();pending.push({name:file.name||'screenshot.png',data,bytes:file.size,attempted:null,uploadId:crypto.randomUUID()});added++;}catch{skipped++;}
  }status(added+' added. '+(skipped?skipped+' skipped (format, size or slot limit). ':'')+'Press Upload all when ready.',skipped?'bad':'good');}finally{working(false);}
}
async function upload(){
  if(busy||!unlocked||!ready||!pending.length)return;
  working(true);let count=0;
  try{while(pending.length){
    const p=pending[0];const index=Array.from({length:MAX},(_,i)=>i+1).find(i=>!saved.has(i));
    if(!index)throw Error('Slot is full. Pending images retained.');
    p.attempted=index;status('Uploading screenshot '+index+'…');
    const d=await request('PUT',{revision:'empty',name:p.name.slice(0,120),data:p.data,uploadId:p.uploadId},slot,index);
    if(d.slot!==slot||d.index!==index||d.saved!==true||!validRevision(d.revision)||d.revision==='empty'||typeof d.name!=='string'||d.bytes!==p.bytes)throw Error('Upload outcome unknown. Load latest before retrying.');
    saved.set(index,{...p,name:d.name,bytes:d.bytes,revision:d.revision,updatedAt:d.updatedAt});pending.shift();count++;
  }status(count+' uploaded. Open the same slot on your phone.','good');}
  catch(e){ready=false;fail(e);if(e.status!==401)status(count+' uploaded. '+e.message+' Load latest to reconcile before retrying.','bad');}finally{working(false);}
}
function discardOne(image){if(busy)return;pending=pending.filter(p=>p!==image);paint();status('Pending screenshot discarded.');}
async function remove(index,image){
  if(busy||!unlocked||!ready||!confirm('Permanently delete Screenshot '+index+'?'))return;
  working(true);try{const d=await request('DELETE',{revision:image.revision},slot,index);if(d.slot!==slot||d.index!==index||d.deleted!==true||d.revision!=='empty')throw Error('Delete outcome unknown. Reload first.');saved.delete(index);closeViewer();status('Screenshot '+index+' deleted.','good');}catch(e){ready=false;fail(e);}finally{working(false);}
}
function imageFile(image) {
  const [head,encoded]=image.data.split(',');
  const type=head.slice(5,-7), raw=atob(encoded), bytes=new Uint8Array(raw.length);
  for(let i=0;i<raw.length;i++) bytes[i]=raw.charCodeAt(i);
  return new File([bytes],image.name,{type});
}
function pngBlob(file) {
  // Clipboard image support is most consistent with PNG; original storage is unchanged.
  if(file.type==='image/png')return Promise.resolve(file);
  return new Promise((resolve,reject)=>{
    const url=URL.createObjectURL(file),img=new Image();
    img.onload=()=>{
      try {
        const canvas=document.createElement('canvas');canvas.width=img.naturalWidth;canvas.height=img.naturalHeight;
        if(!canvas.width||!canvas.height||canvas.width*canvas.height>24000000)throw Error('Image too large to copy');
        const ctx=canvas.getContext('2d');if(!ctx)throw Error('Canvas unavailable');ctx.drawImage(img,0,0);
        canvas.toBlob(blob=>blob?resolve(blob):reject(Error('PNG conversion failed')),'image/png');
      } catch(e){reject(e);} finally{URL.revokeObjectURL(url);}
    };
    img.onerror=()=>{URL.revokeObjectURL(url);reject(Error('Image decode failed'));};img.src=url;
  });
}
function closeViewer(){const d=$('viewer');if(d.open)d.close();$('viewerImage').removeAttribute('src');$('viewerStatus').textContent='';viewerImage=null;}
function openImage(image,title){if(!unlocked||busy||!image)return;viewerImage={image,title};$('viewerTitle').textContent=title;$('viewerImage').src=image.data;$('viewerStatus').textContent='';if(!$('viewer').open)$('viewer').showModal();}
async function copyImage(image,title){
  if(!unlocked||busy||!image)return;
  try{if(!navigator.clipboard?.write||typeof ClipboardItem==='undefined')throw Error('Clipboard unsupported');await navigator.clipboard.write([new ClipboardItem({'image/png':pngBlob(imageFile(image))})]);status(title+' copied. Switch apps and paste.','good');}
  catch{if(unlocked&&!busy)openImage(image,title);status('Direct copy unavailable. Use Share or touch and hold the image.','bad');}
}
async function shareImage(image,title){
  if(!unlocked||busy||!image)return;
  try{const data={files:[imageFile(image)]};if(typeof navigator.share==='function'&&navigator.canShare?.(data)){await navigator.share(data);status('Share sheet completed.','good');}else{openImage(image,title);status('Sharing unavailable here. Touch and hold or use Copy.');}}
  catch(e){if(e.name!=='AbortError'){openImage(image,title);status('Could not share. Try Copy image.','bad');}}
}
function download(image){if(!unlocked||busy||!image)return;try{const url=URL.createObjectURL(imageFile(image)),a=document.createElement('a');a.href=url;a.download=image.name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);status('Download requested.','good');}catch{status('Download failed.','bad');}}
async function lock(){if(busy||!unlocked||(pending.length&&!confirm('Lock and discard pending screenshots?')))return;unlocked=false;ready=false;saved.clear();pending=[];closeViewer();$('password').value='';sessionStorage.setItem(lockKey,'1');working(true);try{await request('POST',{action:'logout'});status('Vault locked.');}catch{status('Local images cleared; server logout could not be confirmed.','bad');}finally{working(false);}}
$('login').onsubmit=e=>{e.preventDefault();login($('password').value);};
for(const b of document.querySelectorAll('[data-slot]'))b.onclick=()=>{if(Number(b.dataset.slot)!==slot||!ready)load(Number(b.dataset.slot));};
$('choose').onclick=()=>$('file').click();$('file').onchange=e=>{const files=[...e.target.files];e.target.value='';select(files);};$('upload').onclick=upload;$('reload').onclick=()=>load();$('lock').onclick=lock;$('discard').onclick=()=>{if(!busy&&confirm('Discard all pending screenshots?')){pending=[];paint();status('Pending screenshots discarded.');}};
$('closeViewer').onclick=closeViewer;$('viewer').addEventListener('close',()=>{if(!$('viewer').open){$('viewerImage').removeAttribute('src');viewerImage=null;}});
$('viewerCopy').onclick=()=>{if(viewerImage)copyImage(viewerImage.image,viewerImage.title);};$('viewerShare').onclick=()=>{if(viewerImage)shareImage(viewerImage.image,viewerImage.title);};$('viewerDownload').onclick=()=>{if(viewerImage)download(viewerImage.image);};
document.addEventListener('paste',e=>{if(!unlocked||busy||!ready)return;const files=[...(e.clipboardData?.items||[])].filter(i=>i.kind==='file'&&i.type.startsWith('image/')).map(i=>i.getAsFile()).filter(Boolean);if(files.length){e.preventDefault();select(files);}});
$('preview').ondragover=e=>{e.preventDefault();if(unlocked&&!busy)$('preview').classList.add('drag');};$('preview').ondragleave=()=>$('preview').classList.remove('drag');$('preview').ondrop=e=>{e.preventDefault();$('preview').classList.remove('drag');select([...(e.dataTransfer?.files||[])]);};
window.addEventListener('beforeunload',e=>{if(pending.length||busy){e.preventDefault();e.returnValue='';}});paint();start();
})();
