// Playwright CLI run-code generator. Values enter only as JSON literals.
import {check,itemId} from './policy.mjs';

// This function is serialized into the Playwright CLI isolated context.
// No imports, local filesystem access, arbitrary evaluation or submission.
export async function runForm(page,p){
  const guard=()=>{
    const match=page.url().match(/^https:\/\/(?:www\.)?avito\.ru(\/[^?#\\\s]*)?(?:[?#][^\r\n]*)?$/);
    if(!match)throw Error('Wrong origin');
    const path=(match[1]||'/').replace(/\/$/,'');
    if(p.kind==='edit'?path!=='/items/edit/'+p.id:!(path==='/additem'||path.startsWith('/additem/')))throw Error('Wrong form or item ID');
  };
  const unique=async selector=>{
    guard();const l=page.locator(selector+':visible');
    if(await l.count()!==1)throw Error('Expected exactly one visible field');
    return l;
  };
  const normalize=s=>String(s).replace(/\r\n?/g,'\n').trim();
  const steps=[
    ['title','input[data-marker="title-field-23/input"]',false],
    ['description','[contenteditable="true"]',true],
    ['priceRub','input[data-marker="price"]',false]
  ];
  // Resolve every requested field before the first write.
  const resolved=[];
  guard();
  for(const [name,selector,rich] of steps){
    if(!Object.hasOwn(p.fields,name))continue;
    const l=await unique(selector);
    if(p.mode==='fill'&&!(await l.isEditable()))throw Error('Field is not editable');
    resolved.push({name,selector,rich});
  }
  const photoCount=async()=>{guard();return page.locator('input[name="images[]"]').count();};
  if(p.mode==='fill'&&p.photos.length){
    if(p.kind!=='create'||await photoCount()!==0)throw Error('Photo replacement requires separate manual review; existing photos preserved');
    if(await page.locator('input[type="file"]').count()!==1)throw Error('Ambiguous photo input');
  }
  const results={};
  for(const {name,selector,rich} of resolved){
    let l=await unique(selector);
    if(p.mode==='fill'){
      guard();await l.fill(String(p.fields[name]),{timeout:5000});await l.blur({timeout:5000});
    }
    l=await unique(selector);
    const actual=rich?await l.innerText({timeout:5000}):await l.inputValue({timeout:5000});
    const match=name==='priceRub'?actual.replace(/[\s\u00a0\u202f]/g,'')===String(p.fields[name]):normalize(actual)===normalize(p.fields[name]);
    if(!match)throw Error('Field readback differs: '+name);
    results[name]=true;
  }
  if(p.mode==='fill'&&p.photos.length){
    guard();const upload=page.locator('input[type="file"]');
    if(await upload.count()!==1||await photoCount()!==0)throw Error('Upload target changed');
    await upload.setInputFiles(p.photos,{timeout:15000});
    const end=Date.now()+30000;
    while(await photoCount()!==p.photos.length&&Date.now()<end)await new Promise(r=>setTimeout(r,250));
    if(await photoCount()!==p.photos.length)throw Error('Upload count not confirmed; inspect form, never retry blindly');
    results.photoCount=p.photos.length;
  }else if(p.mode==='verify'&&p.photos.length){
    if(await photoCount()!==p.photos.length)throw Error('Persisted photo count differs');
    results.photoCount=p.photos.length;
  }
  guard();
  return {checkedFields:results,remainingChecks:'account, city, category, attributes, services, contact, exact photos and unchanged fields require UI verification'};
}
export function renderFormCode(m,images,mode,resultId=null){
  check(['fill','verify'].includes(mode),'Unsupported form operation');
  const id=mode==='verify'?(m.operation==='edit'?m.itemId:resultId):m.itemId;
  if(mode==='verify'||m.operation==='edit')check(itemId(id),'Exact edit ID required');
  const fields={};
  for(const name of ['title','description','priceRub'])if(Object.hasOwn(m.fields,name))fields[name]=m.fields[name];
  const payload={mode,kind:mode==='verify'||m.operation==='edit'?'edit':'create',id:id??null,fields,photos:images.map(x=>x.path)};
  // Exactly one function expression accepted by playwright-cli run-code.
  return 'async page => ('+runForm.toString()+')(page, '+JSON.stringify(payload)+')\n';
}
