import {test} from 'node:test';
import assert from 'node:assert/strict';
import {renderSequence} from './sequence.mjs';
import {renderDirectory} from './render.mjs';
import {mkdtemp,mkdir,readFile,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
test('portable renderer sequence smoke',()=>{
 const v={title:'Preview',participants:[{id:'a',title:'Client'},{id:'b',title:'Handler'}],steps:[{from:'a',to:'b',kind:'call',label:'Request'}]};
 assert.match(renderSequence(v),/class="clew-sequence"/);
 assert.throws(()=>renderSequence({...v,steps:[]}),/Invalid sequence/);
});

test('outcome navigation counts existing records and preserves authored entry and collision IDs',async t=>{
 const root=await mkdtemp(join(tmpdir(),'clew-outcomes-'));
 t.after(()=>rm(root,{recursive:true,force:true}));
 const input=join(root,'input');
 await mkdir(input);
 const body='# Handler\n\n<a id="handler"></a>\n\n<a id="clew-outcomes"></a>\n\n'
  +'<details class="operation-outcomes">\n<summary>Selected results</summary>\n<ul>\n'
  +'<li><p>Accept</p><p><strong>Condition</strong> · Ready</p><p><strong>Limit</strong> · Local</p>'
  +'<span data-clew-outcome-source="source-outcome-1"></span></li>\n'
  +'<li><p>Reject</p><ul><li>Reason</li></ul><span data-clew-outcome-source="source-outcome-2"></span></li>\n</ul>\n</details>\n';
 await writeFile(join(input,'run.md'),body);
 await writeFile(join(input,'empty.md'),'# Empty\n\nNo observed outcome.\n');
 const render=async options=>{
  const output=join(root,options.language??options.theme);
  await renderDirectory(input,output,options);
  const html=await readFile(join(output,'run.html'),'utf8');
  const empty=await readFile(join(output,'empty.html'),'utf8');
  assert.doesNotMatch(empty,/<p class="operation-outcomes-link">/);
  return html;
 };
 for(const [language,label] of [['en','Outcomes'],['ru','\u0418\u0441\u0445\u043e\u0434\u044b']]){
  const html=await render({language});
  assert.ok(html.includes('<a id="handler"></a></p><p class="operation-outcomes-link"><a href="#clew-outcomes-1">'+label+' (2)</a>'));
  assert.ok(html.includes('<a id="clew-outcomes"></a>'));
  assert.ok(html.includes('<details class="operation-outcomes">'));
  assert.ok(html.includes('<summary id="clew-outcomes-1">Selected results</summary>'));
  assert.ok(html.includes('<p>Accept</p><p><strong>Condition</strong> · Ready</p><p><strong>Limit</strong> · Local</p>'));
  assert.equal((html.match(/data-clew-outcome-source=/g)||[]).length,2);
 }
 const neutral=await render({theme:'neutral'});
 assert.doesNotMatch(neutral,/operation-outcomes-link|clew-outcomes-1/);
 assert.ok(neutral.includes('<details class="operation-outcomes">'));
});

test('arrow returns keep existing addresses and do not claim authored arrow IDs',async t=>{
 const root=await mkdtemp(join(tmpdir(),'clew-anchors-'));
 t.after(()=>rm(root,{recursive:true,force:true}));
 const input=join(root,'input'),output=join(root,'output');
 await mkdir(input);
 const value={title:'Preview',participants:[{id:'a',title:'Client'},{id:'b',title:'Handler'}],
  steps:[{from:'a',to:'b',kind:'call',label:'Request'}]};
 const id='clew-sequence-1-step-1-arrow';
 const fence='\x60\x60\x60clew-sequence\n'+JSON.stringify(value)+'\n\x60\x60\x60\n';
 await writeFile(join(input,'heading.md'),'## Clew sequence 1 step 1 arrow\n\n'+fence);
 await writeFile(join(input,'anchor.md'),'<a id = "'+id+'"></a>\n\n'+fence);
 await renderDirectory(input,output);
 for(const name of ['heading','anchor']){
  const html=await readFile(join(output,name+'.html'),'utf8');
  assert.equal(html.split(id).length,2);
  assert.ok(html.includes(name==='heading'?'<h2 id="'+id+'">':'<a id = "'+id+'"></a>'));
  assert.ok(html.includes('<a class="sequence-back" href="#clew-sequence-1-step-1">'));
  assert.ok(html.includes('<li id="clew-sequence-1-step-1">'));
  assert.ok(html.includes('stepArrows.get(id)'));
 }
});
