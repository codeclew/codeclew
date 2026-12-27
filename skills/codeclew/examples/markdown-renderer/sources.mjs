import {readFile} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {dirname,resolve} from 'node:path';
import {htmlIds} from './navigation.mjs';
const sha=b=>'sha256:'+createHash('sha256').update(b).digest('hex');
const escape=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const need=(ok,message)=>{if(!ok)throw Error('Invalid source footer: '+message)};
const stable=v=>JSON.stringify(v,(_k,x)=>x&&typeof x==='object'&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,x[k]])):x);
const sourceKey=(s,withOccurrence=true)=>JSON.stringify([s.service,s.file,s.revision,s.snapshot??null,s.startLine,s.endLine,
 ...(s.evidenceInput?[s.evidenceInput,s.bindingRepository??s.repository??null]:[]),
 ...(withOccurrence&&s.occurrence?[[s.occurrence.snapshot,s.occurrence.blob,s.occurrence.startByte,s.occurrence.endByte]]:[])]);
const checkedClaims=new WeakMap();
const paragraphClaims=new WeakMap();

export async function loadSources(path){
 const value=JSON.parse(await readFile(path,'utf8'));
 need(value.schema==='codeclew-reader-sources/1','unsupported bundle');
 need(sha(await readFile(resolve(dirname(path),value.checkedIndex)))===value.indexFileDigest,'checked index changed');
 const claims=new Map(),paragraphs=new Map();
 for(const p of value.pages){
  const raw=await readFile(resolve(dirname(path),p.map));need(sha(raw)===p.mapFileDigest,'checked map changed: '+p.page);
  const mapped=JSON.parse(raw);
  const excerpts=p.groups.flatMap(g=>g.ranges.map(r=>({...g,...r})));
  // Older bundles carry only line coordinates and must still agree with every bound digest.
  const exactLines=new Set(excerpts.filter(s=>s.occurrence).map(s=>sourceKey(s,false)));
  const boundKey=s=>sourceKey(s,exactLines.has(sourceKey(s,false)));
  const expected=new Map();
  for(const s of mapped.claims.flatMap(c=>c.sources||[])){
   const key=boundKey(s);
   need(!expected.has(key)||expected.get(key)===s.textDigest,'conflicting bound excerpts: '+p.page);
   expected.set(key,s.textDigest);
  }
  const actual=new Map(excerpts.map(s=>[sourceKey(s),sha(Buffer.from(s.text))]));
  need(actual.size===excerpts.length,'duplicate excerpt: '+p.page);
  need(actual.size===expected.size&&[...actual].every(([k,d])=>expected.get(k)===d),'excerpt bytes or coverage changed: '+p.page);
  const declared=new Map(mapped.claims.flatMap(c=>(c.declaredEvidence||[]).map((h,i)=>[h,stable(c.declarations[i])])));
  const delivered=new Map((p.declarations||[]).map(d=>[d.cite,stable(d.record)]));
  need(delivered.size===declared.size&&[...delivered].every(([h,d])=>declared.get(h)===d),'declared bindings changed: '+p.page);
  const bindings=new Map(),ambiguous=new Set();
  for(const claim of mapped.claims){
   if(!/^claim-[1-9][0-9]*$/.test(claim.id)||!Array.isArray(claim.sources)||!claim.sources.length||
      !Array.isArray(claim.evidence)||claim.evidence.length!==claim.sources.length||
      !claim.evidence.every(h=>typeof h==='string'&&h.length))continue;
   const start=claim.location?.startByte,end=claim.location?.endByte;
   if(!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||start<0||end<=start||
      typeof claim.text!=='string'||mapped.markdownDigest!==p.markdownDigest)continue;
   if(bindings.has(start))ambiguous.add(start);
   const refs=claim.sources.map((s,i)=>({key:boundKey(s),handle:claim.evidence[i]}));
   bindings.set(start,{end,text:claim.text,refs});
  }
  for(const start of ambiguous)bindings.delete(start);
  paragraphs.set(p.page,bindings);
  claims.set(p.page,new Map(mapped.claims.filter(c=>typeof c.id==='string'&&/^source-outcome-[1-9][0-9]*$/.test(c.id)&&c.sources?.length)
   .map(c=>[c.id,c.sources.map(boundKey)])));
 }
 checkedClaims.set(value,claims);
 paragraphClaims.set(value,paragraphs);
 return value;
}

function sourcePrefix(html){
 let prefix='clew-source';
 const ids=html.includes('data-clew-paragraph-ref')?htmlIds(html):[];
 while(html.includes('id="'+prefix)||html.includes("id='"+prefix)||ids.some(id=>id.startsWith(prefix)))prefix+='-excerpt';
 return prefix;
}

// Lex the original body once. Top-level token positions distinguish identical
// paragraphs and exclude lists, nested blocks, fenced code and generated HTML.
export function renderWithParagraphSources(marked,markdown,renderer,bundle,file,ui){
 const claims=paragraphClaims.get(bundle)?.get(file);
 const page=bundle?.pages.find(p=>p.page===file);
 const options={gfm:true,renderer};
 if(!claims?.size||!page||markdown.includes('data-clew-paragraph-ref')||markdown.includes('\r'))
  return marked.parse(markdown,options);
 const body=Buffer.from(markdown);
 need(sha(body)===page.markdownDigest,'Markdown changed: '+file);
 const tokens=marked.lexer(markdown,options);
 if(tokens.map(t=>t.raw).join('')!==markdown)return marked.parser(tokens,options);
 const selected=new Map();
 let start=0;
 for(const token of tokens){
  const at=start;
  start+=Buffer.byteLength(token.raw);
  const claim=claims.get(at);
  if(token.type!=='paragraph'||!claim||claim.end>body.length||
     !body.subarray(at,claim.end).equals(Buffer.from(claim.text))||
     token.raw.replace(/\n+$/,'')!==claim.text.replace(/\n+$/,'')||
     token.tokens.some(t=>t.type==='html'))continue;
  const aliases=new Map();
  for(const ref of claim.refs){
   const alias='S'+sha(ref.handle).slice(7,23);
   aliases.set(alias,aliases.has(alias)?null:ref);
  }
  // Resolve the generated markers after the footer has reserved its IDs.
  const marker=(index,kind)=>{
   const id=at+'-'+index+'-'+kind;
   return '<span data-clew-paragraph-ref="'+id+'"></span>';
  };
  // Only an isolated code span may be a citation. Keep expressions and
  // existing links intact, even when they contain a matching identifier.
  const inline=token.tokens.map((t,i)=>{
   const ref=t.type==='codespan'&&t.raw==='`'+t.text+'`'&&aliases.get(t.text);
   const before=token.tokens[i-1]?.raw||'',after=token.tokens[i+1]?.raw||'';
   if(!ref||(before&&!/[\s([{,;]$/u.test(before))||(after&&!/^[\s)\]},;.!?]/u.test(after)))return t;
   const text=marker(claim.refs.indexOf(ref),'inline');
   return {type:'html',raw:text,text};
  });
  const links=new Map();
  claim.refs.forEach((ref,i)=>{if(!links.has(ref.key))links.set(ref.key,marker(i,'list'))});
  const label=escape(ui?.paragraph||'Paragraph sources');
  const details='<details class="paragraph-sources"><summary>'+label+'</summary><div>'+[...links.values()].join(' · ')+'</div></details>\n';
  selected.set(token,{inline,details});
 }
 const paragraph=renderer.paragraph.bind(renderer);
 renderer.paragraph=token=>{
  const match=selected.get(token);
  return match?paragraph({...token,tokens:match.inline})+match.details:paragraph(token);
 };
 return marked.parser(tokens,options);
}

export function sourceFooter(bundle,file,markdown,html,ui,anchors){
 if(!bundle)return '';
 const page=bundle.pages.find(p=>p.page===file);
 need(page&&sha(Buffer.from(markdown))===page.markdownDigest,'Markdown changed: '+file);
 const words=ui||{title:'Sources',empty:'No bound sources for this page.',fragments:'Code fragments'};
 const prefix=sourcePrefix(html);
 const details=[],rows=[];
 page.groups.forEach((g,i)=>{
  const owner=g.evidenceInput?`${g.evidenceInput} / ${g.service}`:g.service;
  const full=`${owner}:${g.file} @ ${g.revision}${g.snapshot?' · '+g.snapshot:''}`;
  const count=new Map();
  for(const r of g.ranges){
   const lines=`${r.startLine}:${r.endLine}`;
   count.set(lines,(count.get(lines)||0)+1);
  }
  const links=g.ranges.map((r,j)=>{
   const id=`${prefix}-${i}-${j}`,lines=r.startLine===r.endLine?String(r.startLine):`${r.startLine}–${r.endLine}`;
   const label=r.occurrence&&count.get(`${r.startLine}:${r.endLine}`)>1
    ? escape(`${lines} · ${words.bytes||'bytes'} [${r.occurrence.startByte}, ${r.occurrence.endByte})`) : lines;
   if(anchors){
    const name=escape(g.file.split('/').at(-1)),title=escape(full);
    const coordinates=title+' — '+label;
    anchors.set(sourceKey({...g,...r}),{
     outcome:`<a href="#${id}" title="${title}">${escape(g.service)} / ${name}:${label}</a>`,
     inline:`<a class="paragraph-source-link" href="#${id}" title="${coordinates}" aria-label="${coordinates}">${name}</a>`,
     list:`<a class="paragraph-source-link" href="#${id}" title="${coordinates}" aria-label="${coordinates}">${name}:${label}</a>`
    });
   }
   details.push(`<details class="source-excerpt"><summary>${escape(full)} — ${label}</summary><pre id="${id}" tabindex="0" role="region" aria-label="${escape(g.file)} — ${label}"><code>${escape(r.text)}</code></pre></details>`);
   return `<a href="#${id}">${label}</a>`;
  });
  rows.push(`<li><span title="${escape(full)}">${escape(g.file.split('/').at(-1))}</span> — ${links.join('; ')}<small>${escape(owner)} · ${escape(g.file)} · ${escape(String(g.revision).slice(0,12))}</small></li>`);
 });
 const declarations=[],seen=new Set();
 for(const d of page.declarations||[]){
  const r=d.record,k=JSON.stringify([r.evidenceInput,r.kind,r.localId,r.basis.recordDigest,r.reviewRun??null,r.basis.answerDigest??null]);if(seen.has(k))continue;seen.add(k);
  const id=`${prefix}-declaration-${declarations.length}`;
  const owner=r.scope==='UNASSIGNED_ROOT'?r.evidenceInput:r.evidenceInput+' / '+r.service;
  const kind=r.basisKind==='SAVED_GLOSSARY'?(words.glossary||'Saved glossary'):r.kind==='TERM_CANDIDATE'?(words.concept||'Declared concept'):(words.catalog||'Declared catalog');
  const qualification=r.basisKind==='SAVED_GLOSSARY'&&r.originalEntry.definition.uncertainty?`<p>${escape(r.originalEntry.definition.uncertainty)}</p>`:'';
  declarations.push(`<li><details class="source-excerpt" id="${id}"><summary>${escape(r.title)}<small>${escape(owner)} · ${escape(kind)}</small></summary>${qualification}<p>${escape(r.id)}</p><small>${escape(words.snapshot||'Snapshot')}: ${escape(r.snapshot)}</small></details></li>`);
 }
 const code=rows.length?`<ul>${rows.join('')}</ul><details class="source-fragments"><summary>${escape(words.fragments)}</summary>${details.join('')}</details>`:declarations.length?'':`<p>${words.empty}</p>`;
 const glossaryOnly=(page.declarations||[]).length&&(page.declarations||[]).every(d=>d.record.basisKind==='SAVED_GLOSSARY');
 const declaredTitle=escape(glossaryOnly?(words.glossary||'Saved glossary'):(words.declared||'Declared information'));
 const declared=declarations.length?`${rows.length?`<h3>${declaredTitle}</h3>`:''}<ul>${declarations.join('')}</ul>`:'';
 return `<section class="page-sources"><h2>${declarations.length&&!rows.length?declaredTitle:words.title}</h2>${code}${declared}</section>`;
}

export function withSourceFooter(bundle,file,markdown,html,ui){
 const claims=bundle&&checkedClaims.get(bundle)?.get(file);
 const paragraphs=paragraphClaims.get(bundle)?.get(file);
 const anchors=(claims?.size||paragraphs?.size)&&new Map();
 const footer=sourceFooter(bundle,file,markdown,html,ui,anchors||null);
 const prefix=sourcePrefix(html);
 const groups=bundle?.pages.find(p=>p.page===file)?.groups;
 html=html.replace(/<span data-clew-step-source="([0-9]+)-([0-9]+)"><\/span>/g,
  (marker,i,j)=>groups?.[i]?.ranges[j]?` <a class="sequence-evidence" href="#${prefix}-${i}-${j}">${escape(ui?.title||'Sources')}</a>`:marker);
 if(!anchors)return html+footer;
 if(paragraphs?.size&&!markdown.includes('data-clew-paragraph-ref')){
  html=html.replace(/<span data-clew-paragraph-ref="([0-9]+)-([0-9]+)-(inline|list)"><\/span>/g,
   (marker,start,index,kind)=>{
    const ref=paragraphs.get(Number(start))?.refs[Number(index)];
    const link=ref&&anchors.get(ref.key)?.[kind];
    need(link,'paragraph source link unavailable: '+file);
    return link;
   });
 }
 return html.replace(/<span data-clew-outcome-source="(source-outcome-[1-9][0-9]*)"><\/span>/g,(marker,id)=>{
  if(!claims.has(id))return marker;
  const links=[...new Set(claims.get(id))].map(key=>anchors.get(key)?.outcome);
  need(links.every(Boolean),'outcome source link unavailable: '+id);
  const title=escape(ui?.title||'Sources'), list=links.join(', ');
  return links.length>4
   ? `<details class="operation-outcome-sources"><summary>${title} (${links.length})</summary><p>${list}</p></details>`
   : `<small class="operation-outcome-sources">${title} · ${list}</small>`;
 })+footer;
}

export const sourcesStyle='.page-sources{border-top:1px solid #ccd5df;margin-top:32px;padding-top:8px}.page-sources small{display:block;color:#435364;font-size:12px}.page-sources li{margin:12px 0}.source-excerpt{margin:8px 0}.source-excerpt summary{cursor:pointer;overflow-wrap:anywhere}.source-excerpt pre{white-space:pre;overflow:auto;max-height:28rem;padding:12px;background:#f1f4f7;font-size:13px}.source-excerpt code{font:inherit}.operation-outcomes{margin-block:1rem}.operation-outcomes summary{cursor:pointer}.operation-outcomes li{margin-block:.9rem}.operation-outcomes p{margin:.25rem 0}.operation-outcome-sources{display:block;overflow-wrap:anywhere}';
export const sourcesScript=`const openSource=(hash=location.hash)=>{let id;try{id=decodeURIComponent(hash.slice(1))}catch{return}const detail=document.getElementById(id)?.closest('.source-excerpt');if(detail){for(let p=detail;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;detail.scrollIntoView()}};openSource();addEventListener('hashchange',()=>openSource());for(const a of document.querySelectorAll('.page-sources a,.operation-outcome-sources a'))a.addEventListener('click',()=>openSource(a.hash));`;
export const paragraphSourcesStyle='.paragraph-sources{margin:-.6rem 0 1rem;color:#435364;overflow-wrap:anywhere}.paragraph-sources>summary{cursor:pointer;width:fit-content;font-size:.875rem!important}.paragraph-sources>div{padding:.25rem 0 .25rem 1rem}.paragraph-source-link{overflow-wrap:anywhere}';
export const paragraphSourcesScript=`for(const a of document.querySelectorAll('.paragraph-source-link'))a.addEventListener('click',()=>openSource(a.hash));`;
