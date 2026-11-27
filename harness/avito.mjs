#!/usr/bin/env node
// Local ledger and preflight; actual browser controls belong to the agent.
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import crypto from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {check,validate,canonical,endpoint,classify,armPolicy,evidencePolicy} from './policy.mjs';
import {renderFormCode} from './form-steps.mjs';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../.avito-local');
const lease=path.join(root,'active.json'),mutex=path.join(root,'mutex');
const hash=v=>crypto.createHash('sha256').update(v).digest('hex');
const now=()=>new Date().toISOString();
function read(p){const s=fs.lstatSync(p);check(s.isFile()&&!s.isSymbolicLink()&&s.size<=1048576,'Invalid JSON file');return JSON.parse(fs.readFileSync(p,'utf8'));}
function privateDir(){
 fs.mkdirSync(root,{recursive:true,mode:0o700});
 const s=fs.lstatSync(root);check(s.isDirectory()&&!s.isSymbolicLink(),'Invalid state directory');
 if(process.platform!=='win32')check((s.mode&0o077)===0,'State directory must be private (chmod 700)');
}
function write(p,v){
 const t=p+'.'+crypto.randomUUID()+'.tmp';let fd;
 try{fd=fs.openSync(t,'wx',0o600);fs.writeFileSync(fd,JSON.stringify(v,null,2)+'\n');fs.fsyncSync(fd);fs.closeSync(fd);fd=undefined;fs.renameSync(t,p);
 if(process.platform!=='win32'){const d=fs.openSync(path.dirname(p),'r');try{fs.fsyncSync(d);}finally{fs.closeSync(d);}}}
 finally{if(fd!==undefined)fs.closeSync(fd);if(fs.existsSync(t))fs.unlinkSync(t);}
}
function locked(fn){
 privateDir();try{fs.mkdirSync(mutex,{mode:0o700});}catch{throw new Error('Ledger busy/stale; reconcile manually, never delete blindly');}
 try{return fn();}finally{fs.rmdirSync(mutex);}
}
function photos(m,manifest){
 if(!m.photos)return [];
 const base=fs.realpathSync(path.resolve(path.dirname(manifest),m.photoRoot));
 check(fs.statSync(base).isDirectory(),'Invalid photo root');
 const seen=new Set();
 return m.photos.map(n=>{
  check(!path.isAbsolute(n),'Photo must be relative to approved root');
  const p=fs.realpathSync(path.resolve(base,n)),rel=path.relative(base,p);
  check(rel&&rel!=='..'&&!rel.startsWith('..'+path.sep)&&!path.isAbsolute(rel),'Photo outside approved root');
  const s=fs.statSync(p);check(s.isFile()&&s.size>0&&s.size<=20*1024*1024,'Photo must be regular file <=20 MiB');
  const ext=path.extname(p).toLowerCase(),b=fs.readFileSync(p);
  check(b.length<=20*1024*1024,'Photo too large');
  const jpeg=b.length>=3&&b[0]===255&&b[1]===216&&b[2]===255;
  const png=b.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10]));
  const webp=b.length>=12&&b.toString('ascii',0,4)==='RIFF'&&b.toString('ascii',8,12)==='WEBP';
  check(['.jpg','.jpeg'].includes(ext)?jpeg:ext==='.png'?png:ext==='.webp'&&webp,'Unsupported photo or signature mismatch');
  const sha=hash(b);check(!seen.has(sha),'Duplicate photo content');seen.add(sha);return {path:p,sha};
 });
}
function load(p){
 check(typeof p==='string','Manifest path required');const m=validate(read(p)),images=photos(m,p);
 const key=hash(canonical([m.account,m.listingKey])),fingerprint=hash(canonical({manifest:m,images}));
 return {m,key,fingerprint,images,file:path.join(root,key+'.json')};
}
function current(x){
 const l=read(lease),s=read(x.file);
 check(l.key===x.key&&l.fingerprint===x.fingerprint&&s.fingerprint===x.fingerprint,'Wrong operation or changed input');return s;
}
function begin(x){return locked(()=>{
 check(!fs.existsSync(lease)&&!fs.existsSync(x.file),'Active operation or already used listing key; reconcile first');
 const s={phase:'prepared',fingerprint:x.fingerprint,updatedAt:now()};
 write(lease,{key:x.key,fingerprint:x.fingerprint});write(x.file,s);return s;
});}
function arm(x,url){return locked(()=>{
 const s=current(x);armPolicy(s,x.m,url);
 const next={...s,phase:'submission_unknown',updatedAt:now()};write(x.file,next);return next;
});}
function record(x,e){return locked(()=>{
 const s=current(x);check(s.phase==='submission_unknown','No armed submission');evidencePolicy(x.m,e);
 const next={...s,phase:'verified',itemId:e.itemId,status:e.status,updatedAt:now()};write(x.file,next);fs.unlinkSync(lease);return next;
});}
function finish(x){return locked(()=>{
 const s=current(x);check(s.phase==='prepared'&&x.m.intent==='prepare','Only prepare-only operation can close here');
 const next={...s,phase:'prepared_only',updatedAt:now()};write(x.file,next);fs.unlinkSync(lease);return next;
});}
function render(x,mode,id){return locked(()=>{
 const s=current(x);
 check(mode==='fill'?s.phase==='prepared':s.phase==='submission_unknown','Wrong ledger phase for form code');
 const code=renderFormCode(x.m,x.images,mode,id);
 const file=path.join(root,x.key+'-'+mode+'-'+crypto.randomUUID()+'.js');
 fs.writeFileSync(file,code,{flag:'wx',mode:0o600});
 return {file,mode,warning:'Private single-use script; verify selected tab and account; delete locally after use'};
});}
function getLocal(origin,route){return new Promise((resolve,reject)=>{
 const req=http.get(origin+route,{headers:{Accept:'application/json'},timeout:3000},res=>{
  if(res.statusCode!==200){res.resume();reject(new Error('CDP HTTP status not 200'));return;}
  let size=0;const chunks=[];res.on('data',c=>{size+=c.length;if(size>1048576){req.destroy(new Error('CDP response too large'));return;}chunks.push(c);});
  res.on('end',()=>{try{resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));}catch{reject(new Error('Invalid CDP response'));}});res.on('error',reject);
 });const timer=setTimeout(()=>req.destroy(new Error('CDP timeout')),4000);req.on('close',()=>clearTimeout(timer));req.on('timeout',()=>req.destroy(new Error('CDP timeout')));req.on('error',reject);
});}
async function inspect(value){
 const origin=endpoint(value),v=await getLocal(origin,'/json/version');
 check(typeof v.Browser==='string'&&typeof v.webSocketDebuggerUrl==='string','Not a Chrome CDP endpoint');
 const ws=new URL(v.webSocketDebuggerUrl),u=new URL(origin);
 check(ws.protocol==='ws:'&&ws.hostname===u.hostname&&ws.port===u.port&&!ws.username&&!ws.password&&!ws.search&&!ws.hash&&/^\/devtools\/browser\/[^/]+$/.test(ws.pathname),'Unexpected CDP websocket');
 const list=await getLocal(origin,'/json/list');check(Array.isArray(list),'Invalid target list');
 return {ok:true,avitoPages:list.filter(t=>t.type==='page').map(t=>classify(t.url)).filter(t=>t.kind!=='foreign')};
}
try{
 const [cmd,arg,extra]=process.argv.slice(2);let out;
 if(cmd==='inspect')out=await inspect(arg);
 else{
  check(['plan','status','begin','arm','record','finish-prepare','render-fill','render-verify'].includes(cmd),'Commands: inspect URL | plan/status/begin MANIFEST | arm MANIFEST PAGE_URL | record MANIFEST EVIDENCE | finish-prepare MANIFEST | render-fill MANIFEST | render-verify MANIFEST [RESULT_ID]');
  const x=load(arg);
  if(cmd==='plan')out={operation:x.m.operation,intent:x.m.intent,listingKey:x.m.listingKey,photos:x.images.length,maxSpendRub:0,fingerprint:x.fingerprint};
  if(cmd==='status'){privateDir();out={phase:fs.existsSync(x.file)?read(x.file).phase:'new',leasePresent:fs.existsSync(lease)};}
  if(cmd==='begin')out=begin(x);
  if(cmd==='arm')out=arm(x,extra);
  if(cmd==='record')out=record(x,read(extra));
  if(cmd==='finish-prepare')out=finish(x);
  if(cmd==='render-fill')out=render(x,'fill');
  if(cmd==='render-verify')out=render(x,'verify',extra);
 }
 console.log(JSON.stringify(out,null,2));
}catch(e){console.error(e instanceof Error&&!e.code&&!(e instanceof SyntaxError)&&!(e instanceof TypeError)?e.message:'Operation failed; inspect local input without exporting secrets');process.exitCode=1;}
