import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,mkdir,readFile,writeFile,rm,symlink} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {pathToFileURL,fileURLToPath} from 'node:url';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {resolve} from 'node:path';
const rendererRoot=pathToFileURL(resolve(process.env.CODECLEW_MARKDOWN_RENDERER)+'/');
const {renderDirectory}=await import(new URL('render.mjs',rendererRoot));
const {validateDraftNavigation,validateNavigation}=await import(new URL('navigation.mjs',rendererRoot));
const {validateSequence,renderSequence}=await import(new URL('sequence.mjs',rendererRoot));

test('CLI through a symlinked entrypoint produces the requested export',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-render-entry-'));
 try{
  const input=join(root,'input');await mkdir(input);await writeFile(join(input,'index.md'),'# Portable CLI\n');
  const alias=join(root,'alias.mjs');await symlink(fileURLToPath(new URL('render.mjs',rendererRoot)),alias);
  const result=await promisify(execFile)(process.execPath,[alias,input,join(root,'html'),'Alias fixture']);
  assert.deepEqual(JSON.parse(result.stdout).files,['index.md']);
  assert.match(await readFile(join(root,'html/index.html'),'utf8'),/Portable CLI/);
 }finally{await rm(root,{recursive:true,force:true})}
});

test('source footers keep local linked ranges and refuse changed excerpts, maps, index and Markdown',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-source-footers-'));
 const sha=s=>'sha256:'+createHash('sha256').update(s).digest('hex');
 try{
  const input=join(root,'input');await mkdir(input);
  const legacy='# Reader\n\nBound text.\n',text='val example = "<literal>"\n';
  const boundOutcome='<span data-clew-outcome-source="source-outcome-1"></span>';
  const unboundOutcome='<span data-clew-outcome-source="source-outcome-2"></span>';
  const body=legacy+'\n'+boundOutcome+'\n\n'+unboundOutcome+'\n';
  const source={service:'one',file:'src/OrderService.kt',revision:'rev-a',snapshot:'snapshot-a',startLine:40,endLine:40,textDigest:sha(text),url:null,repository:null,linkMapping:'MISSING',
   occurrence:{snapshot:'capture-a',blob:'blob-a',startByte:100,endByte:100+Buffer.byteLength(text)}};
  const map=JSON.stringify({claims:[{sources:[source]},{id:'source-outcome-1',sources:[source]}]}),index='{}';
  const bundle={schema:'codeclew-reader-sources/1',checkedIndex:join(root,'index.json'),indexFileDigest:sha(index),pages:[{
   page:'reader.md',markdownDigest:sha(body),map:join(root,'map.json'),mapFileDigest:sha(map),groups:[{
    service:source.service,file:source.file,revision:source.revision,snapshot:source.snapshot,ranges:[{startLine:40,endLine:40,text}]
   }]
  }]};
  const bundleFile=join(root,'sources.json');
  async function reset(){await writeFile(join(root,'index.json'),index);await writeFile(join(root,'map.json'),map);await writeFile(join(input,'reader.md'),body);await writeFile(bundleFile,JSON.stringify(bundle))}
  await reset();await renderDirectory(input,join(root,'good'),{sources:bundleFile,language:'ru'});
  const html=await readFile(join(root,'good/reader.html'),'utf8');
  assert.match(html,/<h2>\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u0438<\/h2>/);
  assert.match(html,/<details class="source-fragments"><summary>/);
  assert.doesNotMatch(html,/<details class="source-fragments" open/);
  assert.ok(html.indexOf('class="source-fragments"')<html.indexOf('class="source-excerpt"'));
  assert.match(html,/href="#clew-source-0-0">40<\/a>/);assert.match(html,/id="clew-source-0-0"/);
  assert.match(html,/<small class="operation-outcome-sources">[^<]*<a href="#clew-source-0-0"[^>]*>one \/ OrderService\.kt:40<\/a>/);
  assert.ok(!html.includes(boundOutcome));
  assert.ok(html.includes(unboundOutcome));
  assert.match(html,/src\/OrderService.kt/);assert.match(html,/&lt;literal>/);assert.doesNotMatch(html,/<literal>|href="https?:/);
  const cases=[
   ()=>writeFile(join(root,'index.json'),'{"changed":true}'),
   ()=>writeFile(join(root,'map.json'),'{"claims":[]}'),
   ()=>writeFile(join(input,'reader.md'),body+'Changed'),
   ()=>writeFile(bundleFile,JSON.stringify({...bundle,pages:[{...bundle.pages[0],groups:[{...bundle.pages[0].groups[0],ranges:[{startLine:40,endLine:40,text:'Changed'}]}]}]}))
  ];
  for(const [i,change] of cases.entries()){
   await reset();await change();const output=join(root,'bad'+i);
   await assert.rejects(renderDirectory(input,output,{sources:bundleFile}),/Invalid source footer/);
   await assert.rejects(readFile(join(output,'reader.html')));
  }
 }finally{await rm(root,{recursive:true,force:true})}
});

test('same-line outcome citations resolve to their exact local excerpts',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-source-coordinates-'));
 const sha=s=>'sha256:'+createHash('sha256').update(s).digest('hex');
 try{
  const input=join(root,'input');await mkdir(input);
  const markers=[1,2,3].map(i=>`<span data-clew-outcome-source="source-outcome-${i}"></span>`);
  const body='# Reader\n\n'+markers.join('\n\n')+'\n';
  const file={service:'one',file:'src/Example.kt',revision:'rev-a',snapshot:'snapshot-a'};
  const ranges=[['foo',50],['bar',55],['foo',60]].map(([text,startByte])=>({startLine:3,endLine:3,text,
   occurrence:{snapshot:'capture-a',blob:'blob-a',startByte,endByte:startByte+3}}));
  const claims=ranges.map(({text,...range},i)=>({id:`source-outcome-${i+1}`,sources:[{...file,...range,textDigest:sha(text)}]}));
  const index='{}', map=JSON.stringify({claims});
  const bundle={schema:'codeclew-reader-sources/1',checkedIndex:'index.json',indexFileDigest:sha(index),pages:[{
   page:'reader.md',markdownDigest:sha(body),map:'map.json',mapFileDigest:sha(map),groups:[{...file,ranges}]
  }]};
  const bundleFile=join(root,'sources.json');
  await writeFile(join(root,'index.json'),index);await writeFile(join(root,'map.json'),map);
  await writeFile(join(input,'reader.md'),body);await writeFile(bundleFile,JSON.stringify(bundle));
  await renderDirectory(input,join(root,'html'),{sources:bundleFile});
  const html=await readFile(join(root,'html/reader.html'),'utf8');
  const links=[...html.matchAll(/class="operation-outcome-sources">[^<]*<a href="#([^"]+)"[^>]*>[^<]+/g)];
  assert.deepEqual(links.map(link=>link[1]),['clew-source-0-0','clew-source-0-1','clew-source-0-2']);
  for(const [i,{text,occurrence}] of ranges.entries()){
   assert.ok(links[i][0].includes(`bytes [${occurrence.startByte}, ${occurrence.endByte})`));
   assert.match(html,new RegExp(`id="${links[i][1]}"[^>]*><code>${text}</code>`));
  }
  const changed=structuredClone(bundle);
  changed.pages[0].groups[0].ranges[2].occurrence.startByte++;
  await writeFile(bundleFile,JSON.stringify(changed));
  await assert.rejects(renderDirectory(input,join(root,'changed'),{sources:bundleFile}),/excerpt bytes or coverage changed/);
  const {occurrence,...lineOnly}=ranges[2];
  changed.pages[0].groups[0].ranges=[lineOnly];
  await writeFile(bundleFile,JSON.stringify(changed));
  await assert.rejects(renderDirectory(input,join(root,'ambiguous'),{sources:bundleFile}),/conflicting bound excerpts/);
 }finally{await rm(root,{recursive:true,force:true})}
});

const sequence=()=>({title:'Two entry branches',participants:[{id:'client',title:'Client'},{id:'handler',title:'Controller.post',target:'post.md#handler'},{id:'stock',title:'Stock API',target:'stock.md'}],steps:[
 {from:'client',to:'handler',kind:'call',label:'POST /v1/items',target:'post.md#handler'},
 {from:'handler',to:'stock',kind:'async',label:'Start a check',condition:'Flag enabled',target:'post.md#check'},
 {from:'handler',to:'stock',kind:'await',label:'Await the started check',condition:'Flag enabled'},
 {from:'stock',to:'handler',kind:'return',label:'Checked value',condition:'Check succeeds'},
 {from:'handler',to:'client',kind:'return',label:'200 result',condition:'Successful request'}]});

test('paragraph sources bind exact UTF-8 positions without interpreting aliases',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-paragraph-sources-'));
 const russian=JSON.parse(await readFile(new URL('assets/ru.json',rendererRoot),'utf8'));
 const sha=s=>'sha256:'+createHash('sha256').update(s).digest('hex');
 const alias=h=>'S'+sha(h).slice(7,23);
 try{
  const input=join(root,'input');await mkdir(input);
  const first='handle-one',second='handle-two';
  const code='`'+alias(first)+'`';
  const example='See '+code+', lines 4–9.';
  const lines=['# Grüße','<a id=clew-source-0-0></a>',example,example,
   'Read '+code+' and `run('+alias(first)+')`.',
   'Read ['+code+'](#path) and '+code+'+1.',
   'Keep '+code+' in <b>HTML</b>.','> '+code,'- '+code,
   'Only a partial claim.','Location mismatch.','No complete binding.','Unknown '+code+'.'];
  const body=lines.join('\n\n')+'\n';
  const entries=[first,second].map((handle,i)=>{
   const text='call'+i+'();',file='src/Value'+i+'.kt';
   const range={startLine:10+i,endLine:11+i,text};
   const group={service:'demo',file,revision:'rev',snapshot:'snapshot'};
   return {handle,group:{...group,ranges:[range]},
    source:{...group,startLine:range.startLine,endLine:range.endLine,textDigest:sha(text)}};
  });
  const claims=lines.slice(2).map((text,index)=>{
   const n=index+2,startByte=Buffer.byteLength(lines.slice(0,n).join('\n\n')+'\n\n');
   const {handle,source}=entries[n===3||n===12?1:0];
   return {id:'claim-'+(index+1),text,evidence:[handle],sources:[source],
    location:{startByte,endByte:startByte+Buffer.byteLength(text)}};
  });
  claims[0].text+='\n\n';claims[0].location.endByte+=2;
  for(const claim of claims.slice(0,2)){
   claim.evidence=entries.map(e=>e.handle);
   claim.sources=entries.map(e=>e.source);
  }
  claims[1].sources.reverse();
  claims[7].text='Only a partial';claims[7].location.endByte=claims[7].location.startByte+Buffer.byteLength(claims[7].text);
  claims[8].location.startByte++;
  claims[9].evidence=[];
  const map=JSON.stringify({claims,markdownDigest:sha(body)}),index='{}';
  const bundle={schema:'codeclew-reader-sources/1',checkedIndex:'index.json',indexFileDigest:sha(index),
   pages:[{page:'reader.md',markdownDigest:sha(body),map:'map.json',mapFileDigest:sha(map),groups:entries.map(e=>e.group)}]};
  const sources=join(root,'sources.json');
  await writeFile(join(root,'index.json'),index);await writeFile(join(root,'map.json'),map);
  await writeFile(join(input,'reader.md'),body);await writeFile(sources,JSON.stringify(bundle));
  for(const options of [{language:'en'},{language:'ru'},{theme:'neutral'}]){
   const output=join(root,options.language||options.theme);
   await renderDirectory(input,output,{sources,...options});
   const html=await readFile(join(output,'reader.html'),'utf8');
   assert.equal(await readFile(join(input,'reader.md'),'utf8'),body);
   assert.equal(await readFile(join(root,'map.json'),'utf8'),map);
   assert.doesNotMatch(html,/data-clew-paragraph-ref/);
   if(options.theme==='neutral'){
    assert.doesNotMatch(html,/paragraph-source/);
    assert.ok(html.includes('<code>'+alias(first)+'</code>'));
    continue;
   }
   const blocks=[...html.matchAll(/<details class="paragraph-sources"><summary>(.*?)<\/summary><div>(.*?)<\/div><\/details>/g)];
   assert.equal(blocks.length,5);
   assert.ok(blocks.every(b=>b[1]===(options.language==='ru'?russian.sources.paragraph:'Paragraph sources')));
   for(const block of blocks.slice(0,2)){
    assert.match(block[2],/Value0\.kt:10–11/);
    assert.match(block[2],/Value1\.kt:11–12/);
    assert.match(block[2],/href="#clew-source-excerpt-0-0" title="[^"]+10–11" aria-label="[^"]+10–11">Value0\.kt:10–11<\/a>/);
   }
   assert.equal((html.match(/<p>See <code>S[0-9a-f]{16}<\/code>, lines 4–9\.<\/p>/g)||[]).length,2);
   assert.doesNotMatch(html,/<p>[^<]*<a class="paragraph-source-link"/);
   assert.ok(html.includes('<p>Read <code>'+alias(first)+'</code> and <code>run('+alias(first)+')</code>.</p>'));
   assert.ok(html.includes('<code>run('+alias(first)+')</code>'));
   assert.ok(html.includes('<a href="#path"><code>'+alias(first)+'</code></a>'));
   assert.ok(html.includes('<code>'+alias(first)+'</code>+1'));
   assert.ok(html.includes('Unknown <code>'+alias(first)+'</code>.'));
   assert.ok(html.includes('id="clew-source-excerpt-0-0"'));
  }
 }finally{await rm(root,{recursive:true,force:true})}
});

test('authored sequences render every step with explicit timing, conditions and local links',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-sequence-'));
 try{
  const input=join(root,'input');await mkdir(input);
  await writeFile(join(input,'post.md'),'# Entry\n\n## Handler\n\n```clew-sequence\n'+JSON.stringify(sequence())+'\n```\n\n## Check\n\nBound explanation.\n');
  await writeFile(join(input,'stock.md'),'# Stock\n');
  for(const theme of ['codeclew','neutral']){
   const a=join(root,theme),b=join(root,theme+'-again');
   await renderDirectory(input,a,{theme});await renderDirectory(input,b,{theme});
   const html=await readFile(join(a,'post.html'),'utf8');assert.equal(html,await readFile(join(b,'post.html'),'utf8'));
   assert.doesNotMatch(html,/language-clew-sequence|<pre>/);assert.match(html,/<figure class="clew-sequence">/);
   assert.match(html,/class="sequence-message await"/);assert.match(html,/class="sequence-message return reverse"/);
   assert.match(html,/<details class="sequence-text" open><summary>Steps<\/summary><div data-rich-block-type="detailsContent"><ol>/);
   assert.match(html,/href="stock.html"/);assert.match(html,/href="post.html#check"/);
   assert.match(html,/<div class="sequence-actors"><span>Client<\/span><span><a href="post.html#handler">Controller.post<\/a>/);
   assert.match(html,/<a href="#clew-sequence-1-step-2-detail">2\. Hand off<\/a>/);
   assert.match(html,/<li id="clew-sequence-1-step-2">[\s\S]*?<a href="post.html#check">Start a check<\/a>/);
   assert.match(html,/class="sequence-diagram" role="group" aria-label="Two entry branches"/);
   assert.doesNotMatch(html,/class="sequence-diagram" aria-hidden/);
   for(const step of sequence().steps){assert.ok(html.includes(step.label));if(step.condition)assert.ok(html.includes(step.condition))}
   assert.equal((html.match(/class="sequence-direction"/g)||[]).length,5);
   assert.match(html,/@media\(max-width:700px\).*sequence-scroll,.sequence-hint\{display:none\}/);
  }
  await renderDirectory(input,join(root,'ru'),{language:'ru'});
  const words=JSON.parse(await readFile(new URL('assets/ru.json',rendererRoot),'utf8'));
  const localized=await readFile(join(root,'ru/post.html'),'utf8');
  assert.ok(localized.includes(words.sequence.await));
  assert.ok(localized.includes('<summary>'+words.sequence.steps+'</summary><div data-rich-block-type="detailsContent"><ol>'));
 }finally{await rm(root,{recursive:true,force:true})}
});

test('publisher links keep explicit anchors when headings have matching slugs',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-explicit-id-'));
 try{
  const input=join(root,'input');await mkdir(input);
  const data='# Data\n\n## Events\n\n<a id="events"></a>\n\n'
   +'<span id=events-1></span>\n\n<!-- <i id="events-2"></i> -->\n\n'
   +'<div aria-label=" id=events-2"></div>\n\n## Events\n';
  await writeFile(join(input,'data.md'),data);
  for(const name of ['request-publisher','update-publisher']){
   const target=name+'.md#handler';
   const diagram={title:'Publish a pending event',participants:[
    {id:'runner',title:'Runner'},{id:'handler',title:'Publisher',target},
    {id:'broker',title:'Broker',target:'data.md#events'}],steps:[
    {from:'runner',to:'handler',kind:'call',label:'Invoke publisher',target},
    {from:'handler',to:'broker',kind:'await',label:'Publish the event',target:'data.md#events'}]};
   await writeFile(join(input,name+'.md'),'# Publisher\n\n<a id="handler"></a>\n\n```clew-sequence\n'+JSON.stringify(diagram)+'\n```\n');
  }
  const output=join(root,'output');
  await renderDirectory(input,output);
  const html=await readFile(join(output,'data.html'),'utf8');
  assert.match(html,/<a id="events"><\/a>/);
  assert.match(html,/<h2 id="events-2">Events<\/h2>/);
  assert.match(html,/<h2 id="events-3">Events<\/h2>/);
  for(const name of ['request-publisher','update-publisher']){
   const publisher=await readFile(join(output,name+'.html'),'utf8');
   assert.match(publisher,/<a href="data.html#events">Publish the event<\/a>/);
  }
  await writeFile(join(input,'data.md'),data+'\n<a id="events"></a>\n');
  await assert.rejects(renderDirectory(input,join(root,'duplicate')),/data\.md#events: anchor missing or ambiguous/);
 }finally{await rm(root,{recursive:true,force:true})}
});

test('sequence schema rejects ambiguity, invented kinds and broken destinations before writing',async()=>{
 for(const mutate of [v=>v.participants.push(v.participants[0]),v=>v.steps[0].from='missing',v=>v.steps[0].kind='ack',v=>v.steps[0].ordered=true,v=>v.steps[0].target='https://example.org/x.md',v=>v.steps[0].condition='']){
  const v=sequence();mutate(v);assert.throws(()=>validateSequence(v),/Invalid sequence/);
 }
 const root=await mkdtemp(join(tmpdir(),'clew-sequence-invalid-'));
 try{
  const input=join(root,'input');await mkdir(input);
  for(const bad of ['missing.md','post.md#absent']){
   const v=sequence();v.participants[1].target=bad;v.participants[2].target=undefined;v.steps.forEach(s=>delete s.target);
   await writeFile(join(input,'post.md'),'# Handler\n\n```clew-sequence\n'+JSON.stringify(v)+'\n```\n');
   await assert.rejects(renderDirectory(input,join(root,'output')),/page does not exist|anchor missing/);
   await assert.rejects(readFile(join(root,'output/post.html')));
  }
  const invalid=sequence();invalid.steps[0].from='no-such-participant';
  await writeFile(join(input,'post.md'),'```clew-sequence\n{bad}\n```\n\n```clew-sequence\n'+JSON.stringify(invalid)+'\n```');
  await assert.rejects(renderDirectory(input,join(root,'bad-schema')),/Invalid sequence.*unknown participant/);
 }finally{await rm(root,{recursive:true,force:true})}
});

test('a malformed sequence fence keeps literal code, later diagrams and every page',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-sequence-fallback-'));
 try{
  const input=join(root,'input');await mkdir(input);
  const bad='{"bad":"</code><script>1</script> &amp; href="stock.md"';
  const fence=(tag,value)=>'```'+tag+'\n'+value+'\n```\n\n';
  const page='# Entry\n\n## Handler\n\n'+fence('clew-sequence',bad)
   +fence('clew-sequence',JSON.stringify(sequence()))+fence('json','{"bad":}')+'## Check\n\nProse after both diagrams.\n';
  await writeFile(join(input,'post.md'),page);
  await writeFile(join(input,'stock.md'),'# Stock\n\nA second page.');
  const words=JSON.parse(await readFile(new URL('assets/ru.json',rendererRoot),'utf8'));
  for(const [language,warning] of [['en','because its JSON is invalid'],['ru',words.sequence.invalidJson]]){
   const output=join(root,language);
   const result=await promisify(execFile)(process.execPath,[fileURLToPath(new URL('render.mjs',rendererRoot)),
    input,output,'Entries','--lang',language]);
   assert.deepEqual(JSON.parse(result.stdout).files,['post.md','stock.md']);
   const html=await readFile(join(output,'post.html'),'utf8');
   assert.ok(html.includes(warning));
   assert.ok(html.includes('<pre><code class="language-clew-sequence">{&quot;bad&quot;:&quot;&lt;/code&gt;&lt;script&gt;1&lt;/script&gt; &amp;amp; href=&quot;stock.md&quot;</code></pre>'));
   assert.doesNotMatch(html,/<script>1<\/script>/);
   assert.ok(html.includes('<pre><code class="language-json">{&quot;bad&quot;:}'));
   assert.equal([...html.matchAll(/<figure class="clew-sequence">/g)].length,1);
   assert.match(html,/id="clew-sequence-1-step-1"/);
   assert.ok(html.includes('Prose after both diagrams.'));
   assert.ok((await readFile(join(output,'stock.html'),'utf8')).includes('A second page.'));
  }
 }finally{await rm(root,{recursive:true,force:true})}
});

test('Codeclew pages retain semantic tables, titles, stable links and inline components',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-markdown-'));
 try{
  const input=join(root,'input');await mkdir(input);
  const component='<section id="original"><table><tr><td>Exact &amp; original</td></tr></table></section>';
  await writeFile(join(input,'index.md'),'# Home\n\n[Fields](fields.html#repeat-1)\n');
  await writeFile(join(input,'fields.md'),'# Human field title\n\n| Field | Meaning |\n| --- | --- |\n| `id` | Identity |\n\n## Repeat\n\n## Repeat\n\n'+component+'\n');
  const a=join(root,'one'),b=join(root,'two');
  await renderDirectory(input,a,{label:'Project "quoted" <label>',language:'ru'});
  await renderDirectory(input,b,{label:'Project "quoted" <label>',language:'ru'});
  for(const name of ['index.html','fields.html','favicon.svg'])assert.deepEqual(await readFile(join(a,name)),await readFile(join(b,name)));
  const html=await readFile(join(a,'fields.html'),'utf8');
  const words=JSON.parse(await readFile(new URL('assets/ru.json',rendererRoot),'utf8'));
  assert.ok(html.includes(words.skip));assert.ok(html.includes(words.pages));assert.ok(html.includes(words.table));
  assert.match(html,/<html lang="ru">/);assert.match(html,/<title>Human field title — Project &quot;quoted&quot; &lt;label>/);
  assert.match(html,/<a href="fields.html" aria-current="page">Human field title<\/a>/);
  assert.match(html,/<table>\n<thead>/);assert.match(html,/<td><code>id<\/code><\/td>/);
  assert.match(html,/id="repeat-1"/);assert.ok(html.includes(component));
  assert.match(html,/href="favicon.svg"/);assert.deepEqual(await readFile(join(a,'favicon.svg')),await readFile(new URL('assets/favicon.svg',rendererRoot)));
  assert.equal((html.match(/<svg aria-hidden="true" focusable="false"/g)||[]).length,2);
  assert.doesNotMatch(html,/<(?:input|button)\b/);assert.doesNotMatch(html,/\b(?:href|src)="(?:data:|https?:)/);
 }finally{await rm(root,{recursive:true,force:true})}
});

test('neutral option retains the previous ordinary reader and route rewriting',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-neutral-'));
 try{
  const input=join(root,'input');await mkdir(input);await writeFile(join(input,'one.md'),'# One\n\n[Again](one.md#one)\n');
  const output=join(root,'output');await renderDirectory(input,output,{label:'Comparison',theme:'neutral'});
  const html=await readFile(join(output,'one.html'),'utf8');assert.match(html,/<title>Comparison<\/title>/);
  assert.match(html,/href="one.html#one"/);assert.match(html,/>one<\/a>/);assert.doesNotMatch(html,/reader-brand|favicon.svg/);
  await assert.rejects(renderDirectory(input,join(root,'bad'),{theme:'unrecognized'}));
 }finally{await rm(root,{recursive:true,force:true})}
});

function fixtureNavigation(){return {
 schema:'codeclew-markdown-navigation/1',home:{title:'Atlas',target:'welcome.md'},
 services:[{id:'bridge',title:'Bridge <one>',overview:'hub.md',pages:['hub.md','work.md','data.md','notes.md'],starts:[{title:'Accept input',kind:'http',target:'work.md#incoming',summary:'Stores the accepted request.'},{title:'Sweep pending',kind:'scheduled',target:'work.md#sweep',summary:'Processes pending records.'}],data:[{title:'Record fields',target:'data.md'}]}],
 routes:[{id:'journey',title:'Shared journey',target:'journey.md#entry',origin:{service:'bridge',title:'Accept input',kind:'http',target:'work.md#incoming'},participants:[{service:'bridge',title:'Intake role',role:'Receives <request>.',target:'work.md#incoming',section:'journey.md#entry'},{service:'bridge',title:'Background role',role:'Processes the record.',target:'work.md#sweep',section:'journey.md#entry'}]}]
}}
const navigationPages=[
 {file:'welcome.md',html:'<h1 id="atlas">Atlas</h1>'},{file:'hub.md',html:'<h1>Bridge</h1><p>Purpose.</p>'},
 {file:'work.md',html:'<h2 id="incoming">Incoming</h2><h2 id="sweep">Sweep</h2>'},
 {file:'data.md',html:'<h1>Fields</h1>'},{file:'notes.md',html:'<h1>Notes</h1>'},
 {file:'journey.md',html:'<h2 id="entry">Entry</h2>'},{file:'index.md',html:'<h1>Appendix</h1>'}
];

test('all navigation readers preserve only array-valued optional systems metadata',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-navigation-systems-'));
 try{
  const input=join(root,'input'),config=join(root,'navigation.json');
  await mkdir(input);
  for(const p of navigationPages)await writeFile(join(input,p.file),p.html+'\n');
  const files=navigationPages.map(p=>p.file);
  const invalid=/Invalid navigation \/services\/0\/systems: expected array/;
  const cases=[
   ['omitted',undefined],['empty',[]],['one',['example']],['opaque',[{},'work.md',null]],
   ['null',null,invalid],['scalar','example',invalid],['object',{},invalid],
   ['unknown',[],/Invalid navigation \/services\/0: unknown property/,s=>s.extra=true],
   ['missing',[],/Invalid navigation \/services\/0\/starts\/0\/target: page does not exist/,s=>s.starts[0].target='missing.md']
  ];
  let baseline;
  for(const [name,systems,diagnostic,change] of cases){
   const value=fixtureNavigation(),service=value.services[0];
   if(systems!==undefined)service.systems=systems;
   change?.(service);
   const validators=[()=>validateDraftNavigation(value,files),()=>validateNavigation(value,navigationPages)];
   for(const validate of validators){
    if(diagnostic)assert.throws(validate,diagnostic,name);
    else{
     const [retained]=validate().services;
     assert.equal(Object.hasOwn(retained,'systems'),systems!==undefined,name);
     assert.deepEqual(retained.systems,systems,name);
    }
   }
   await writeFile(config,JSON.stringify(value));
   const output=join(root,name);
   const cli=promisify(execFile)(process.execPath,[fileURLToPath(new URL('render.mjs',rendererRoot)),input,output,'--navigation',config]);
   if(diagnostic){
    await assert.rejects(cli,error=>diagnostic.test(error.stderr),name);
    await assert.rejects(readFile(join(output,'hub.html')),name);
   }else{
    await cli;
    const pages=await Promise.all(files.map(file=>readFile(join(output,file.replace(/\.md$/,'.html')))));
    baseline??=pages;
    assert.deepEqual(pages,baseline,name);
   }
  }
 }finally{await rm(root,{recursive:true,force:true})}
});

test('explicit generic navigation preserves content, roles, ownership and fallback destinations',async()=>{
 const root=await mkdtemp(join(tmpdir(),'clew-navigation-'));
 try{
  const input=join(root,'input');await mkdir(input);
  for(const p of navigationPages)await writeFile(join(input,p.file),p.html+'\n');
  const config=join(root,'navigation.json');await writeFile(config,JSON.stringify(fixtureNavigation()));
  const output=join(root,'output');await renderDirectory(input,output,{navigation:config});
  const hub=await readFile(join(output,'hub.html'),'utf8'),work=await readFile(join(output,'work.html'),'utf8'),route=await readFile(join(output,'journey.html'),'utf8');
  assert.match(hub,/<details class="service-navigation" open>/);
  assert.match(hub,/href="welcome.html"/);assert.match(hub,/Bridge &lt;one>/);
  assert.match(hub,/href="work.html#sweep"/);assert.match(hub,/Scheduled/);
  assert.match(hub,/href="notes.html"/);assert.match(hub,/href="index.html"/);
  assert.ok(hub.includes('<h1 id="bridge">Bridge</h1><p>Purpose.</p><section class="service-hub"'));
  assert.match(work,/<nav class="reader-breadcrumb"/);assert.ok(work.includes(navigationPages[2].html));
  assert.match(route,/Receives &lt;request>/);assert.match(route,/Intake role/);assert.match(route,/Background role/);
  const legacy=join(root,'legacy');await renderDirectory(input,legacy);
  assert.doesNotMatch(await readFile(join(legacy,'hub.html'),'utf8'),/<nav class="reader-breadcrumb"|<section class="service-hub"/);
  const neutral=join(root,'neutral');await renderDirectory(input,neutral,{navigation:config,theme:'neutral'});
  assert.doesNotMatch(await readFile(join(neutral,'hub.html'),'utf8'),/<nav class="reader-breadcrumb"|<section class="service-hub"/);
  const sparse=fixtureNavigation();sparse.services[0].starts=[];sparse.services[0].data=[];sparse.routes=[];
  const sparseOutput=join(root,'sparse');await renderDirectory(input,sparseOutput,{navigation:sparse});
  const sparseHtml=await readFile(join(sparseOutput,'hub.html'),'utf8');assert.doesNotMatch(sparseHtml,/<section class="service-hub"/);assert.match(sparseHtml,/href="work.html"/);
 }finally{await rm(root,{recursive:true,force:true})}
});

test('invalid navigation refuses missing targets, wrong ownership and missing origin participation',()=>{
 const cases=[
  [v=>v.services[0].starts[0].target='missing.md','page does not exist'],
  [v=>v.services[0].starts[0].target='work.md#absent','anchor missing'],
  [v=>v.services[0].starts[0].target='https://example.org/x.md','flat Markdown'],
  [v=>v.services[0].data[0].target='journey.md#entry','owned page'],
  [v=>v.routes[0].participants[0].service='unknown','unknown service'],
  [v=>v.routes[0].participants=[],'origin service must also be represented'],
  [v=>v.services[0].pages.push('work.md'),'duplicate page ownership'],
  [v=>v.services[0].starts[0].kind='imagined','expected http'],
  [v=>v.routes[0].participants[0].section='work.md#incoming','route page'],
  [v=>v.unexpected=true,'unknown property']
 ];
 for(const [change,message] of cases){const value=fixtureNavigation();change(value);assert.throws(()=>validateNavigation(value,navigationPages),new RegExp(message))}
 const value=fixtureNavigation();assert.equal(validateNavigation(value,navigationPages).routes[0].participants.length,2);
 const spaced=fixtureNavigation();spaced.services[0].pages[3]='field notes.md';
 const spacedPages=navigationPages.map(p=>p.file==='notes.md'?{...p,file:'field notes.md'}:p);
 assert.equal(validateNavigation(spaced,spacedPages).owners.get('field notes.md'),'bridge');
 const falseAnchor=navigationPages.map(p=>p.file==='work.md'?{...p,html:'<div data-id="incoming"></div><p> id="incoming"</p>'}:p);
 assert.throws(()=>validateNavigation(fixtureNavigation(),falseAnchor),/anchor missing/);
});
