// Pure validation; no network or filesystem.
export function check(ok,message){if(!ok)throw new Error(message);}
const own=(o,k)=>Object.hasOwn(o,k);
const plain=o=>o!==null&&typeof o==='object'&&!Array.isArray(o)&&Object.getPrototypeOf(o)===Object.prototype;
const text=(s,n)=>typeof s==='string'&&s.trim().length>0&&s.length<=n&&!/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/u.test(s);
const key=s=>typeof s==='string'&&/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$/.test(s);
export const itemId=s=>typeof s==='string'&&/^[1-9]\d{0,19}$/.test(s);
function shape(o,allowed,required=[]){check(plain(o)&&Object.keys(o).every(k=>allowed.includes(k))&&required.every(k=>own(o,k)),'Invalid or unknown JSON fields');}
export function endpoint(s){
 const m=typeof s==='string'&&s.match(/^http:\/\/127\.0\.0\.1:([1-9]\d{0,4})\/?$/);
 check(m&&Number(m[1])<=65535,'CDP requires explicit IPv4 loopback HTTP port, no token/path');
 return 'http://127.0.0.1:'+m[1];
}
export function classify(s){
 // Strict origin and pathname, not substring or arbitrary redirect.
 const m=typeof s==='string'&&s.match(/^https:\/\/(?:www\.)?avito\.ru(\/[^?#\\\s]*)?(?:[?#][^\r\n]*)?$/);
 if(!m)return {kind:'foreign'};
 const p=(m[1]||'/').replace(/\/$/,'');
 let x;
 if((x=p.match(/^\/items\/edit\/([1-9]\d{0,19})$/)))return {kind:'edit',id:x[1]};
 if((x=p.match(/^\/cpxpromo\/([1-9]\d{0,19})$/)))return {kind:'financial_or_promo',id:x[1]};
 if(p==='/pro/performance')return {kind:'financial_or_promo'};
 if(p==='/additem'||p.startsWith('/additem/'))return {kind:'create'};
 if(p==='/profile/pro/items'||p==='/profile/items')return {kind:'cabinet'};
 return {kind:'other'};
}
export function validate(m){
 shape(m,['version','account','listingKey','operation','intent','itemId','city','address','category','facts','fields','photos','photoRoot','maxSpendRub'],['version','account','listingKey','operation','intent','city','facts','fields','maxSpendRub']);
 check(m.version===1&&key(m.account)&&key(m.listingKey),'Invalid version/account/listingKey');
 check(['create','edit'].includes(m.operation)&&['prepare','apply'].includes(m.intent),'Invalid operation/intent');
 check(m.maxSpendRub===0,'Only zero additional spend supported');
 check(text(m.city,120)&&Array.isArray(m.facts)&&m.facts.length>0&&m.facts.length<=100&&m.facts.every(s=>text(s,3000)),'Confirmed city and facts required');
 const f=m.fields;shape(f,['title','description','priceRub','startingPrice','attributes','services','contact']);
 check(Object.keys(f).length>0||(Array.isArray(m.photos)&&m.photos.length>0),'Empty change set');
 for(const [k,n] of [['title',200],['description',20000]])if(own(f,k))check(text(f[k],n),'Invalid '+k);
 const price=v=>Number.isSafeInteger(v)&&v>0&&v<=1000000000;
 if(own(f,'priceRub'))check(price(f.priceRub),'Invalid price');
 if(own(f,'startingPrice'))check(typeof f.startingPrice==='boolean','Invalid startingPrice');
 if(own(f,'contact'))check(['messages','calls_and_messages','calls'].includes(f.contact),'Invalid contact');
 if(own(f,'attributes')){
  check(Array.isArray(f.attributes)&&f.attributes.length<=80,'Invalid attributes');
  for(const a of f.attributes){shape(a,['label','value'],['label','value']);check(text(a.label,200)&&(text(a.value,500)||typeof a.value==='boolean'||(Array.isArray(a.value)&&a.value.length>0&&a.value.length<=20&&a.value.every(v=>text(v,200)))),'Invalid attribute');}
  check(new Set(f.attributes.map(a=>a.label)).size===f.attributes.length,'Duplicate attribute');
 }
 if(own(f,'services')){
  check(Array.isArray(f.services)&&f.services.length<=30,'Invalid services');
  for(const a of f.services){shape(a,['name','priceRub','startingPrice'],['name','priceRub','startingPrice']);check(text(a.name,200)&&price(a.priceRub)&&typeof a.startingPrice==='boolean','Invalid service');}
  check(new Set(f.services.map(a=>a.name)).size===f.services.length,'Duplicate service');
 }
 if(own(m,'address'))check(text(m.address,500),'Invalid address');
 if(own(m,'category'))check(Array.isArray(m.category)&&m.category.length>0&&m.category.length<=8&&m.category.every(v=>text(v,120)),'Invalid category');
 if(m.operation==='create')check(!own(m,'itemId')&&own(m,'address')&&own(m,'category')&&['title','description','priceRub'].every(k=>own(f,k)),'Create requires address/category/title/description/price; no item ID');
 else check(itemId(m.itemId),'Edit needs exact item ID');
 if(own(m,'photos')||own(m,'photoRoot'))check(text(m.photoRoot,4096)&&Array.isArray(m.photos)&&m.photos.length>0&&m.photos.length<=30&&m.photos.every(v=>text(v,4096))&&new Set(m.photos).size===m.photos.length,'Explicit photo root and unique files required');
 return m;
}
export function canonical(v){
 if(Array.isArray(v))return '['+v.map(canonical).join(',')+']';
 if(v!==null&&typeof v==='object')return '{'+Object.keys(v).sort().map(k=>JSON.stringify(k)+':'+canonical(v[k])).join(',')+'}';
 return JSON.stringify(v);
}
export function armPolicy(st,m,url){
 check(m.intent==='apply'&&st.phase==='prepared','Submit not authorized or already attempted');
 const p=classify(url);
 check(m.operation==='create'?p.kind==='create':p.kind==='edit'&&p.id===m.itemId,'Wrong page for submission');
}
export function evidencePolicy(m,e){
 shape(e,['itemId','status','cabinetUrl','fieldsVerified','photosVerified','accountVerified'],['itemId','status','cabinetUrl','fieldsVerified','photosVerified','accountVerified']);
 check(itemId(e.itemId)&&(m.operation==='create'||e.itemId===m.itemId),'Wrong item ID');
 check(classify(e.cabinetUrl).kind==='cabinet','Cabinet evidence required; promo is not success');
 check(['active','moderation','hidden_limit','saved_inactive','rejected'].includes(e.status),'Unknown status');
 check(e.fieldsVerified===true&&e.photosVerified===true&&e.accountVerified===true,'Reopen and verify account, fields and photos');
}
