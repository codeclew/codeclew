import {readFile,writeFile,readdir,mkdir,realpath,open} from 'node:fs/promises';
import {resolve,join,basename} from 'node:path';
import {pathToFileURL,fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
import {createHash} from 'node:crypto';
import {validateDocsetRoutes,REGISTRY_BYTES} from './docset-routes.mjs';
import {docsetView,routeStyle,routeWords} from './route-view.mjs';
import {htmlIds,validateNavigation,validateDraftNavigation,navigationView,insertHub} from './navigation.mjs';
import {renderSequence,checkSequenceTargets,resolveCatalogSequenceLinks} from './sequence.mjs';
import {loadSources,withSourceFooter,sourcesStyle,sourcesScript,renderWithParagraphSources,paragraphSourcesStyle,paragraphSourcesScript} from './sources.mjs';
const require=createRequire(import.meta.url);
const {marked}=await import(pathToFileURL(require.resolve('marked')));
const escape=s=>s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const invalidSequenceJson='Could not read the sequence diagram because its JSON is invalid. The original block follows.';

function displayEntryLabel(labels,target,text){
 const entry=labels?.[target?.replace(/\.(?:html|md)#(?:handler|behavior)$/u,'.md#handler')];
 return entry&&entry.original===text?entry.title:text;
}

function outcomeNavigation(html,label){
 const ids=new Set(htmlIds(html));
 const links=[];
 // Count direct records before the source footer inserts nested disclosures.
 html=html.replace(/<details class="operation-outcomes">(\s*<summary>[\s\S]*?<\/summary>\s*<ul>)([\s\S]*?)(<\/ul>\s*<\/details>)/g,
  (block,opening,records,closing)=>{
   let count=0,depth=0;
   for(const [,close,tag] of records.matchAll(/<(\/?)(ul|ol|li)\b[^>]*>/gi)){
    if(tag.toLowerCase()!=='li')depth+=close?-1:1;
    else if(!close&&depth===0)count++;
   }
   if(!count)return block;
   let id='clew-outcomes',suffix=0;
   while(ids.has(id))id='clew-outcomes-'+(++suffix);
   ids.add(id);
   links.push('<a href="#'+id+'">'+escape(label)+' ('+count+')</a>');
   return '<details class="operation-outcomes">'+opening.replace('<summary>','<summary id="'+id+'">')+records+closing;
  });
 if(!links.length)return html;
 const jump='<p class="operation-outcomes-link">'+links.join(' · ')+'</p>';
 // Keep the entry visible when arriving via the existing #handler anchor.
 const entry=html.match(/<p>\s*<a id="handler"><\/a>\s*<\/p>|<h[1-6] id="handler">[\s\S]*?<\/h[1-6]>/);
 const heading=entry??html.match(/<h1\b[^>]*>[\s\S]*?<\/h1>/);
 const at=heading?heading.index+heading[0].length:0;
 return html.slice(0,at)+jump+html.slice(at);
}

function renderMarkdown(markdown,sequences,words,file,entryLabel,presentation){
 let prefix='clew-sequence';
 while(['id="',"id='",'id='].some(start=>markdown.includes(start+prefix)))prefix+='-steps';
 let diagram=0;
 const renderer=new marked.Renderer();
 const link=renderer.link.bind(renderer);
 renderer.link=token=>{
  const [label]=token.tokens;
  if(token.tokens.length!==1||!['text','codespan'].includes(label.type))return link(token);
  const text=entryLabel(token.href,label.text);
  return text===label.text?link(token):link({...token,tokens:[{...label,text}]});
 };
 const code=renderer.code.bind(renderer);
 renderer.code=token=>{
  if(token.lang?.trim()!=='clew-sequence')return code(token);
  let value;
  try{value=JSON.parse(token.text)}
  catch(error){
   if(!(error instanceof SyntaxError))throw error;
   return `<p class="sequence-json-warning">${escape(words?.invalidJson??invalidSequenceJson)}</p>\n<pre><code class="language-clew-sequence">${escape(token.text).replaceAll('>','&gt;')}</code></pre>\n`;
  }
  const html=renderSequence(value,words,entryLabel,{...presentation,id:prefix+'-'+(++diagram)});sequences.push(value);return html;
 };
 let html=presentation.theme==='codeclew'&&presentation.sourceBundle
  ?renderWithParagraphSources(marked,markdown,renderer,presentation.sourceBundle,file,presentation.sourceWords)
  :marked.parse(markdown,{gfm:true,renderer});
 // Authored targets own their IDs even when the matching heading appears first.
 const usedIds=new Set(htmlIds(html));
 const nextSuffix=new Map();
 html=html.replace(/<h([1-6])>(.*?)<\/h\1>/gs,(_,level,title)=>{
  const base=title.replace(/<[^>]*>/g,'').toLowerCase().replace(/[^\p{L}\p{N}\s-]/gu,'').trim().replace(/\s+/g,'-');
  let suffix=nextSuffix.get(base)??0;
  let id=suffix===0?base:`${base}-${suffix}`;
  while(usedIds.has(id))id=`${base}-${++suffix}`;
  usedIds.add(id);
  nextSuffix.set(base,suffix+1);
  // Compute the existing heading ID from the original label before projecting its display text.
  const original=level==='1'?plain(title):null;
  const text=original===null?null:entryLabel(file+'#handler',original);
  const display=text===original?title:title.startsWith('<code>')?`<code>${escape(text)}</code>`:escape(text);
  return `<h${level} id="${escape(id)}">${display}</h${level}>`;
 }).replace(/href="([^"#]+)\.md(#[^"]*)?"/g,(_,path,anchor)=>`href="${path}.html${anchor||''}"`);
 return presentation.interactive?outcomeNavigation(html,presentation.outcomeLabel):html;
}

// Retained byte-for-byte for callers comparing existing neutral publications.
function neutralPage(html,files,label){
 const nav=files.map(f=>`<a href="${escape(f.replace(/\.md$/,'.html'))}">${escape(basename(f,'.md'))}</a>`).join(' · ');
 return `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${escape(label)}</title><style>body{margin:0;color:#16202b;background:#fff;font:17px/1.6 system-ui,sans-serif}header,main{max-width:92ch;margin:auto;padding:1.5rem}header{border-bottom:1px solid #dce2e8}nav{font-size:.9rem}h1,h2,h3{line-height:1.2;margin-top:1.7em}a{color:#175aab}code{font-family:ui-monospace,monospace;font-size:.88em}pre{padding:1rem;background:#f1f4f7;overflow:auto;border-radius:6px}table{border-collapse:collapse;display:block;overflow:auto}th,td{padding:.6rem;border:1px solid #ccd5df;text-align:left}blockquote{margin-left:0;padding-left:1rem;border-left:3px solid #ccd5df;color:#435364}</style><header><strong>${escape(label)}</strong><nav>${nav}</nav></header><main>${html}</main></html>`;
}

const plain=s=>s.replace(/<[^>]*>/g,'').replace(/&(?:amp|lt|gt|quot|#39);/g,x=>({'&amp;':'&','&lt;':'<','&gt;':'>','&quot;':'"','&#39;':"'"}[x]));
function decoration(svg){
 return svg.slice(svg.indexOf('<svg')).replace(/<title\b[^>]*>.*?<\/title>/gs,'').replace(/\s(?:role|aria-labelledby)="[^"]*"/g,'').replace('<svg','<svg aria-hidden="true" focusable="false"');
}

async function registryBytes(path){
 const file=await open(path,'r');try{
  const stat=await file.stat();if(!stat.isFile()||stat.size>REGISTRY_BYTES)throw Error('Docset routes require a regular file at most 1 MiB');
  const data=Buffer.alloc(REGISTRY_BYTES+1);let used=0;
  while(used<data.length){const {bytesRead}=await file.read(data,used,data.length-used,null);if(!bytesRead)break;used+=bytesRead}
  if(used>REGISTRY_BYTES)throw Error('Docset routes input exceeds 1 MiB');return data.subarray(0,used);
 }finally{await file.close()}
}

export async function renderDirectory(input,output,{label='Documentation',theme='codeclew',language='en',navigation,sources,docsetRoutes,docset,docsetVersion,entryLabels}={}){
 if(!['codeclew','neutral'].includes(theme)||!['en','ru'].includes(language))throw new Error('Use --theme codeclew|neutral and --lang en|ru');
 input=resolve(input);output=resolve(output);
 const files=(await readdir(input)).filter(x=>x.endsWith('.md')).sort();
 const sourceBundle=sources?await loadSources(sources):null;
 const labels=entryLabels?JSON.parse(await readFile(entryLabels,'utf8')):null;
 const entryLabel=(target,text)=>displayEntryLabel(labels,target,text);
 const locale=language==='ru'?JSON.parse(await readFile(new URL('./assets/ru.json',import.meta.url),'utf8')):null;
 const manifest=typeof navigation==='string'?JSON.parse(await readFile(navigation,'utf8')):navigation;
 const systems=new Map(),names=new Map();
 for(const service of (manifest===undefined?[]:validateDraftNavigation(manifest,files).services)){
  const system={id:service.id,title:service.title,target:service.overview.file};
  for(const name of [service.id,service.title.toLowerCase()])
   names.set(name,names.has(name)&&names.get(name)!==system?null:system);
  for(const start of service.starts)systems.set(start.to.file,system);
  systems.set(service.overview.file,system);
 }
 const independentConditions=['Independent trigger, if the poll selects the visible row',
  'Independent start, if it reads the same database and key'];
 for(const kind of ['poll','storage']){
  const condition=locale?.documentationPages.processRoutes.protocols[kind].condition;
  if(condition)independentConditions.push(condition);
 }
 const sourcePages=new Map(sourceBundle?.pages.map(p=>[p.page,p.groups]));
 const sequences=[],sequenceWords=locale?.sequence;
 const pages=await Promise.all(files.map(async file=>{
  const markdown=await readFile(join(input,file),'utf8');
  const html=withSourceFooter(sourceBundle,file,markdown,renderMarkdown(markdown,sequences,sequenceWords,file,entryLabel,
   {systems,names,independentConditions,sources:sourcePages.get(file),interactive:theme==='codeclew',
    outcomeLabel:locale?.operationOutcomes??'Outcomes',sourceBundle,theme,sourceWords:locale?.sources}),locale?.sources);
  const heading=html.match(/<h1\b[^>]*>(.*?)<\/h1>/s);
  return {file,html,title:heading?plain(heading[1]):basename(file,'.md')};
 }));
 if(sourceBundle&&(sourceBundle.pages.length!==files.length||new Set(sourceBundle.pages.map(p=>p.page)).size!==files.length))throw Error('Source footer page inventory mismatch');
 checkSequenceTargets(sequences,pages);
 const sequenceStyle=sequences.length?await readFile(new URL('./assets/sequence.css',import.meta.url),'utf8'):'';
 const explicit=manifest===undefined?null:validateNavigation(manifest,pages);
 if(labels&&explicit)for(const service of explicit.services)for(const start of service.starts){
  start.title=entryLabel(start.target,start.title);
  start.summary=entryLabel(start.target,start.summary);
 }
 let registryInfo=null,registryModel=null;
 const routeOptions=[docsetRoutes,docset,docsetVersion];
 if(routeOptions.some(x=>x!==undefined)){
  if(routeOptions.some(x=>x===undefined)||!explicit)throw Error('Docset routes require --navigation, --docset-routes, --docset and --docset-version');
  const raw=typeof docsetRoutes==='string'?await registryBytes(docsetRoutes):Buffer.from(JSON.stringify(docsetRoutes));
  if(raw.length>REGISTRY_BYTES)throw Error('Docset routes input exceeds 1 MiB');
  registryModel=validateDocsetRoutes(JSON.parse(raw),explicit,docset,docsetVersion);
  if(labels)for(const route of registryModel.routes){
   if(route.origin.status!=='known')continue;
   const origin=route.occurrences.find(o=>o.id===route.origin.occurrence);
   if(origin.to.kind!=='LOCAL_DOCSET')continue;
   const target=origin.to.href;
   route.origin={...route.origin,title:entryLabel(target,route.origin.title)};
   origin.role=entryLabel(target,origin.role);
  }
  registryInfo={docset,version:docsetVersion,registryDigest:'sha256:'+createHash('sha256').update(raw).digest('hex'),remoteTargets:'DECLARED_NOT_FETCHED',localTargets:'CHECKED'};
 }
 resolveCatalogSequenceLinks(sequences,pages,registryModel);
 await mkdir(output,{recursive:true});
 let assets;
 if(theme==='codeclew'){
  const directory=fileURLToPath(new URL('./assets/',import.meta.url));
  const [reader,type,style,icon,cat]=await Promise.all(['reader.css','typography.css','markdown.css','favicon.svg','cat-standing.svg'].map(x=>readFile(join(directory,x),'utf8')));
  assets={style:reader+'\n'+type+'\n'+style+'\n'+sequenceStyle,icon,cat};
  await writeFile(join(output,'favicon.svg'),icon);
 }
 const words=locale||{skip:'Skip to content',pages:'Pages',navigation:'Documentation pages',table:'Table; scroll horizontally when needed',documentation:'Documentation',services:'Services',overview:'Overview',starts:'Starts here',data:'Data',participation:'Shared-route participation',routes:'Cross-service routes',otherPages:'Other pages',breadcrumb:'Current location',serviceNavigation:'Service navigation',routeParticipants:'Route participants',origin:'Route origin',inRoute:'In this route',kind_http:'HTTP',kind_kafka:'Kafka',kind_scheduled:'Scheduled',kind_background:'Background',kind_manual:'Manual',kind_other:'Other'};
 const ordered=[...pages].sort((a,b)=>Number(b.file==='index.md')-Number(a.file==='index.md'));
 const home=explicit?explicit.home.to.href:files.includes('index.md')?'index.html':files[0]?.replace(/\.md$/,'.html');
 for(const {file,html,title} of pages){
  let prefix='clew-route';while(html.includes('id="'+prefix)||html.includes("id='"+prefix))prefix+='-nav';
  const cross=registryModel?docsetView(registryModel,file,{...routeWords,...locale?.docsets,triggerLabels:Object.fromEntries(['http','kafka','scheduled','background','manual','other'].map(k=>[k,words['kind_'+k]]))},prefix):null;
  let page;
  if(theme==='neutral'){page=neutralPage(html,files,label);if(sequenceStyle)page=page.replace('</style>',sequenceStyle+'</style>')}
  else{
   let mainId='clew-reader-main';while(html.includes(`id="${mainId}"`))mainId+='-content';
   const view=explicit?navigationView(explicit,file,words,cross?.extra):null;
   const links=view?view.menu:ordered.map(p=>`<a href="${escape(p.file.replace(/\.md$/,'.html'))}"${p.file===file?' aria-current="page"':''}>${escape(p.title)}</a>`).join('');
   const sequenceScript=`
const sequenceNarrow=matchMedia('(max-width:700px)');
const stepLinks=document.querySelectorAll('.sequence-scroll a[href^="#"][href$="-detail"]');
const stepArrows=new Map([...stepLinks].map(link=>[link.hash.slice(1,-'-detail'.length),link]));
const openReaderTarget=()=>{
 let id;try{id=decodeURIComponent(location.hash.slice(1))}catch{return}
 const target=document.getElementById(id);
 if(target?.matches('details.operation-outcomes > summary')){
  target.parentElement.open=true;
  target.focus({preventScroll:true});
  target.scrollIntoView({block:'start'});
  return;
 }
 const arrow=stepArrows.get(id);
 if(arrow&&!sequenceNarrow.matches){
  const figure=arrow.closest('.clew-sequence');
  // Move focus out of the disclosure before closing it.
  arrow.focus({preventScroll:true});
  figure.querySelector('.sequence-text').open=false;
  arrow.scrollIntoView({block:'nearest',inline:'nearest'});
  const lanes=figure.querySelector('.sequence-actors');
  const top=lanes.getBoundingClientRect().top;
  const margin=document.querySelector('.reader-nav').offsetHeight+16;
  if(arrow.closest('.sequence-row').getBoundingClientRect().bottom-top+margin<=innerHeight)scrollBy(0,top-margin);
  else arrow.scrollIntoView({block:'center',inline:'nearest'});
  return;
 }
 const step=arrow?document.getElementById(arrow.hash.slice(1)):target;
 const trace=step?.closest('.sequence-text');
 if(trace){
  trace.open=true;
  step.focus({preventScroll:true});
  step.scrollIntoView({block:'center'});
 }
};
const syncSequences=()=>{
 for(const trace of document.querySelectorAll('.sequence-text')){
  if(!trace.contains(document.activeElement))trace.open=sequenceNarrow.matches;
 }
 requestAnimationFrame(openReaderTarget);
};
syncSequences();sequenceNarrow.addEventListener('change',syncSequences);
addEventListener('hashchange',openReaderTarget);
for(const link of document.querySelectorAll('.sequence-scroll a[href$="-detail"],.sequence-back,.operation-outcomes-link a')){
 link.addEventListener('click',event=>{
  if(!event.ctrlKey&&!event.metaKey&&!event.shiftKey&&!event.altKey&&link.hash===location.hash)
   requestAnimationFrame(openReaderTarget);
 });
}
`;
   const script=sequenceScript+`const menu=document.querySelector('.guide-local-navigation');const narrow=matchMedia('(max-width:950px)');const resize=()=>{menu.open=!narrow.matches};resize();narrow.addEventListener('change',resize);for(const table of document.querySelectorAll('main table')){const region=document.createElement('div');region.className='table-scroll';region.tabIndex=0;region.setAttribute('role','region');region.setAttribute('aria-label',${JSON.stringify(words.table)});table.before(region);region.append(table);for(const th of table.querySelectorAll('thead th'))th.scope='col'}`;
   const locationScript=`const syncLocation=()=>{let id='';try{id=decodeURIComponent(location.hash.slice(1))}catch{}const target=id?document.getElementById(id):null;const heading=target&&target.tagName!=='MAIN'?(target.matches('h1,h2,h3,h4,h5,h6')?target:target.querySelector('h1,h2,h3,h4,h5,h6')):null;const crumb=document.querySelector('.breadcrumb-section');if(crumb){crumb.hidden=!heading;crumb.replaceChildren();if(heading){crumb.append(' / ');const link=document.createElement('a');link.href='#'+encodeURIComponent(id);link.textContent=heading.textContent;link.setAttribute('aria-current','location');crumb.append(link)}}for(const link of document.querySelectorAll('.guide-local-navigation a[data-page]')){if(link.dataset.page===document.body.dataset.readerPage&&link.dataset.fragment){if(link.dataset.fragment===id)link.setAttribute('aria-current','location');else link.removeAttribute('aria-current')}}};syncLocation();addEventListener('hashchange',syncLocation);`;
   page=`<!doctype html><html lang="${language}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#12334e"><title>${escape(title)} — ${escape(label)}</title><link rel="icon" type="image/svg+xml" href="favicon.svg"><style>${assets.style}</style></head><body class="markdown-reader" data-reader-page="${escape(file)}"><a class="skip-link" href="#${mainId}">${escape(words.skip)}</a><header class="reader-nav"><a class="reader-brand" href="${escape(home||'#')}">${decoration(assets.icon)}<span>Codeclew</span></a><span class="reader-project">${escape(label)}</span></header><div class="guide-layout"><aside class="guide-toc"><details class="guide-local-navigation" open><summary>${escape(words.pages)}</summary><nav aria-label="${escape(words.navigation)}">${links}</nav></details></aside><main class="reader-guide" id="${mainId}">${view?view.breadcrumb:''}${insertHub(html,(view?.hub||'')+(cross?.hub||''))}<footer class="markdown-footer">${decoration(assets.cat)}<span>Codeclew · ${escape(words.documentation)}</span></footer></main></div><script>${script}${view?locationScript:''}</script></body></html>`;
  }
  if(cross){
   if(theme==='neutral')page=page.replace('<main>'+html,'<main>'+insertHub(html,cross.hub));
   page=page.replace('</style>',routeStyle+'</style>').replace('<meta charset="utf-8">','<meta charset="utf-8"><meta name="codeclew-docset" content="'+escape(docset)+'"><meta name="codeclew-docset-version" content="'+escape(docsetVersion)+'"><meta name="codeclew-registry-digest" content="'+registryInfo.registryDigest+'">').replace('</body>',cross.script+'</body>');
   if(theme==='neutral')page=page.replace('</html>',cross.script+'</html>');
  }
  if(sourceBundle){
   const style=sourcesStyle+(theme==='codeclew'?paragraphSourcesStyle:'');
   const script=sourcesScript+(theme==='codeclew'?paragraphSourcesScript:'');
   page=page.replace('</style>',style+'</style>').replace('</main>','</main><script>'+script+'</script>');
  }
  await writeFile(join(output,file.replace(/\.md$/,'.html')),page);
 }
 return {input,output,files,theme,language,renderer:'marked; authored Markdown and checked source components retained',...(registryInfo?{crossDocsetRoutes:registryInfo}:{})};
}

const entry=process.argv[1]?await realpath(process.argv[1]).catch(()=>null):null;
if(entry&&pathToFileURL(entry).href===import.meta.url){
 const args=process.argv.slice(2);const input=args.shift(),output=args.shift();
 if(!input||!output)throw new Error('Usage: node render.mjs INPUT OUTPUT [LABEL] [--theme codeclew|neutral] [--lang en|ru] [--navigation FILE] [--sources BUNDLE] [--entry-labels FILE] [--docset-routes FILE --docset ID --docset-version VERSION]');
 const options={};if(args.length&&!args[0].startsWith('--'))options.label=args.shift();
 while(args.length){const key=args.shift(),value=args.shift();if(!value)throw new Error('Missing renderer option value: '+key);if(key==='--theme')options.theme=value;else if(key==='--lang')options.language=value;else if(key==='--navigation')options.navigation=value;else if(key==='--sources')options.sources=value;else if(key==='--entry-labels')options.entryLabels=value;else if(key==='--docset-routes')options.docsetRoutes=value;else if(key==='--docset')options.docset=value;else if(key==='--docset-version')options.docsetVersion=value;else throw new Error('Unknown renderer option: '+key)}
 console.log(JSON.stringify(await renderDirectory(input,output,options)));
}
