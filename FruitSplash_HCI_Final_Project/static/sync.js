/* Per-participant local checkpoint buffer. A successful server acknowledgment removes only that revision. */
window.FruitSync=(()=>{
 const prefix='fs-hci-final-v3:';
 async function api(path,body){const opts=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};const r=await fetch(path,{...opts,credentials:'same-origin',cache:'no-store',signal:typeof AbortSignal.timeout==='function'?AbortSignal.timeout(15000):undefined});let d;try{d=await r.json();}catch{throw Error('Server response unavailable.');}if(!r.ok)throw Error(d.error||'Request failed.');return d;}
 function key(pid,sid){return prefix+pid+':'+sid;}
 function put(pid,record){localStorage.setItem(key(pid,record.session_id),JSON.stringify(record));}
 function pending(pid){const p=prefix+pid+':',out=[];for(let i=0;i<localStorage.length;i++){const k=localStorage.key(i);if(k?.startsWith(p)){try{out.push(JSON.parse(localStorage.getItem(k)));}catch{throw Error('Local recovery record is unreadable. Contact Linh Nguyen.');}}}return out;}
 function ack(pid,record,rev){const k=key(pid,record.session_id),s=localStorage.getItem(k);if(s&&JSON.parse(s).revision<=rev)localStorage.removeItem(k);}
 async function send(pid,record){const r=await api('/api/save',record);ack(pid,record,r.saved_revision);return r;}
 async function recover(pid){for(const r of pending(pid))await send(pid,r);return pending(pid).length;}
 return {api,put,pending,ack,send,recover};
})();
