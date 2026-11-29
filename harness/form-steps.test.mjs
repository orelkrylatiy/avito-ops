import test from 'node:test';
import assert from 'node:assert/strict';
import {runForm,renderFormCode} from './form-steps.mjs';

const title='input[data-marker="title-field-23/input"]:visible';
const description='[contenteditable="true"]:visible';
const price='input[data-marker="price"]:visible';
function fake(url='https://www.avito.ru/additem',ambiguous=false){
 const values=new Map([[title,'old'],[description,'old'],[price,'1']]);
 const fills=[];let photos=0;
 const page={url:()=>url,locator:s=>({
  count:async()=>s==='input[name="images[]"]'?photos:s===description&&ambiguous?2:1,
  isEditable:async()=>true,
  fill:async v=>{fills.push(s);values.set(s,v);},
  blur:async()=>{},
  innerText:async()=>values.get(s),
  inputValue:async()=>values.get(s),
  setInputFiles:async p=>{photos=p.length;}
 })};
 return {page,values,fills};
}
const payload={kind:'create',mode:'fill',fields:{title:'Текст',description:'Строка 1\nСтрока 2',priceRub:700},photos:[]};
test('fill and verify three fields',async()=>{
 const x=fake();const r=await runForm(x.page,payload);
 assert.equal(x.fills.length,3);assert.equal(r.checkedFields.description,true);assert.equal(x.values.get(price),'700');
});
test('foreign origin and ambiguous editor cause no writes',async()=>{
 for(const x of [fake('https://avito.ru.evil.test/additem'),fake('https://www.avito.ru/additem',true)]){
  await assert.rejects(runForm(x.page,payload));assert.equal(x.fills.length,0);
 }
});
test('edit checks exact item id, photo replacement blocked before any write',async()=>{
 const x=fake('https://www.avito.ru/items/edit/123');
 await assert.rejects(runForm(x.page,{...payload,kind:'edit',id:'124'}));
 await assert.rejects(runForm(x.page,{...payload,kind:'edit',id:'123',photos:['/tmp/image.jpg']}));
 assert.equal(x.fills.length,0);
});
test('create upload count verified',async()=>{
 const x=fake();const r=await runForm(x.page,{...payload,photos:['/tmp/image.jpg']});
 assert.equal(r.checkedFields.photoCount,1);
});
test('verify is read only and rejects mismatch',async()=>{
 const x=fake('https://www.avito.ru/items/edit/123');
 await assert.rejects(runForm(x.page,{...payload,kind:'edit',mode:'verify',id:'123'}));
 assert.equal(x.fills.length,0);
});
test('generated code is a function and safely preserves quoted text',async()=>{
 const x=fake();const value='"; throw Error("not code"); //';
 const code=renderFormCode({operation:'create',fields:{title:value}},[],'fill');
 const fn=Function('return ('+code+')')();
 await fn(x.page);assert.equal(x.values.get(title),value);
});
test('Slovak-language text stays deterministic across Unicode and paragraphs',async()=>{
 const x=fake();
 const slovakTitle='Словацкий язык — офлайн-тест';
 const slovakDescription='Тестовая строка: Dobrý deň.\nВторая строка: ď, ľ, š, ž.';
 const code=renderFormCode({operation:'create',fields:{title:slovakTitle,description:slovakDescription}},[],'fill');
 const fn=Function('return ('+code+')')();
 await fn(x.page);
 assert.equal(x.values.get(title),slovakTitle);
 assert.equal(x.values.get(description),slovakDescription);
});
