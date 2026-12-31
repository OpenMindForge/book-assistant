<script setup>
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue';
import GraphProgress from '../../shared/GraphProgress.vue';
import BookHeader from '../../shared/BookHeader.vue';
import { fetchJson, pageLabel } from '../../shared/http.js';

const data = ref({books:[], nodes:[], edges:[]});
const selected = ref(new URLSearchParams(location.search).get('book') || '');
const filter = ref(''), category = ref(''), current = ref(''), error = ref(''), busy = ref(false);
const status = { idle:'尚未建图', stale:'需更新', building:'正在建图', ready:'已启用', paused:'仅本地检索', failed:'建图失败', disabled:'未配置', offline:'服务不可用' };
const active = computed(() => data.value.books.find(b => b.id === selected.value));
const includes = item => !active.value || item.books.includes(active.value.id);
const edges = computed(() => data.value.edges.filter(includes));
const nodes = computed(() => {
  const degree = new Map();
  for (const {a,b} of edges.value) for (const id of [a,b]) degree.set(id,(degree.get(id)||0)+1);
  return data.value.nodes.filter(includes).sort((a,b) => (degree.get(b.id)||0)-(degree.get(a.id)||0));
});
const matches = computed(() => nodes.value.filter(n => (!category.value || n.type === category.value) &&
  n.id.toLowerCase().includes(filter.value.trim().toLowerCase())));
const center = computed(() => nodes.value.find(n => n.id === current.value) || matches.value[0]);
const links = computed(() => {
  const name = center.value?.id;
  return edges.value.filter(e => e.a===name || e.b===name).map(e => ({...e,id:e.a===name?e.b:e.a}));
});
const sources = ref([]);
watch([center,selected], async ([node],_,cleanup) => {
  sources.value=[];
  if (!node) return;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  const books = data.value.books.filter(b => node.books.includes(b.id) && (!active.value || b.id===selected.value));
  const rows = await Promise.all(books.map(async b => {
    try {
      const query = new URLSearchParams({name:node.id});
      for(const id of node.refs?.[b.id] || []) query.append('chunks',id);
      const hits = await fetchJson('/api/books/'+b.id+'/mentions?'+query,{signal:controller.signal});
      return {...b,hits};
    } catch { return {...b,hits:[],failed:true}; }
  }));
  if (!controller.signal.aborted) sources.value=rows;
});
watch(selected,()=>{category.value='';filter.value='';current.value='';});
watch([category,filter],()=>{current.value='';});
const tasks = computed(()=>data.value.books.filter(b=>b.state==='building' && includes(b)));
const label = b => ({interrupted:'建图已中断',unavailable:'进度暂不可用',suspended:'建图已暂停',pausing:'正在暂停',resuming:'正在恢复'})[b.progress?.stage] || status[b.state];
let timer;
function schedule(){
  clearTimeout(timer);
  if(!lifetime.signal.aborted && data.value.books.some(b=>['building','offline'].includes(b.state)))
    timer=setTimeout(poll,4000);
}
async function poll(){
  const snapshot=data.value;
  const updates=await Promise.all(snapshot.books.filter(b=>['building','offline'].includes(b.state)).map(async b=>{
    try {
      const result=await fetchJson('/api/books/'+b.id+'/graph/status',{method:'POST',headers:{'X-Book-Graph':'1'},signal:lifetime.signal});
      return {b,result};
    } catch {return {b,result:{state:'building',progress:{...b.progress,stage:'unavailable'}}};}
  }));
  if (snapshot!==data.value || lifetime.signal.aborted || busy.value) return;
  if(updates.some(({result})=>result.state!=='building'))return refresh();
  updates.forEach(({b,result})=>Object.assign(b,result));
  schedule();
}
const lifetime = new AbortController();
async function refresh(action='',focus='') {
  if (busy.value) return;
  clearTimeout(timer);
  busy.value=true;
  error.value='';
  try {
    if (action) await fetchJson('/api/books/'+active.value.id+'/graph/'+action,{
      signal:lifetime.signal, method:'POST',headers:{'X-Book-Graph':'1'}});
    data.value=await fetchJson('/api/atlas?focus='+encodeURIComponent(focus),{signal:lifetime.signal,cache:'no-store'});
    if (data.value.offline) error.value='图谱暂时不可用，仍可在书架中使用本地问答。';
  } catch(e) { error.value=e.message; }
  finally {
    busy.value=false;
    schedule();
  }
}
onMounted(()=>refresh());
onBeforeUnmount(()=>{lifetime.abort();clearTimeout(timer);});
const zoom=ref(1), coords=ref({}), offset=ref({x:0,y:0}), canvas=ref(null);
let drag=null;
function reset(){coords.value={};zoom.value=1;offset.value={x:0,y:0};}
watch(()=>center.value?.id,reset);
function scale(f){zoom.value=Math.max(.5,Math.min(3,zoom.value*f));}
const satellites=computed(()=>links.value.slice(0,16).map((e,i,list)=>{
  const angle=2*Math.PI*i/list.length-Math.PI/2;
  const r=list.length>9 && i%2 ? 160 : 247;
  return {...e,...(coords.value[i]||{x:Math.cos(angle)*r*1.15,y:Math.sin(angle)*r})};
}));
function point(event){return new DOMPoint(event.clientX,event.clientY).matrixTransform(canvas.value.getScreenCTM().inverse());}
function begin(event,i=-1){
  if(event.button!==0)return;
  canvas.value.setPointerCapture(event.pointerId);
  drag={i,start:point(event),base:i<0?offset.value:satellites.value[i],moved:false};
}
function move(event){
  if(!drag)return;
  const p=point(event), {i,start,base}=drag, dx=p.x-start.x, dy=p.y-start.y;
  if(!drag.moved && Math.hypot(dx,dy)<4)return;
  drag.moved=true;
  if(i<0)offset.value={x:base.x+dx,y:base.y+dy};
  else coords.value[i]={x:base.x+dx/zoom.value,y:base.y+dy/zoom.value};
}
function end(){
  if(drag && !drag.moved && drag.i>=0)current.value=drag.base.id;
  drag=null;
}
const compact = s => s.length>10?s.slice(0,9)+'…':s;
</script>

<template>
<BookHeader :shortcuts="[['/roundtable','圆桌讨论'],['/model-settings','模型配置']]" />
<main class="atlas">
  <header><h1>知识图谱</h1><span v-if="tasks.length && !nodes.length">{{ tasks.length }} 本书的建图进度 · 自动同步</span><span v-else>{{ nodes.length }} 个实体　{{ edges.length }} 条关系</span>
    <button :disabled="busy" @click="refresh()">{{ busy?'读取中…':'刷新图谱' }}</button></header>
  <p v-if="error" role="alert">{{ error }}</p>
  <div class="layout">
    <aside>
      <h2>我的书架</h2>
      <button class="book" :aria-pressed="!active" @click="selected=''">全部书籍 <small>{{ data.books.length }}</small></button>
      <button v-for="b in data.books" :key="b.id" class="book" :aria-pressed="selected===b.id" @click="selected=b.id">
        {{ b.title }}<small>{{ label(b) }}<template v-if="b.progress?.done!=null"> · {{ b.progress.done }}/{{ b.progress.total }}</template></small>
      </button>
      <template v-if="active">
        <h2>本书检索</h2>
        <select :key="active.id+active.mode+active.state+busy" v-if="['ready','paused'].includes(active.state)" aria-label="本书检索方式" :disabled="busy"
          :value="active.state==='paused'?'stop':active.mode" @change="refresh($event.target.value)">
          <option value="stop">本地原文</option><option value="hybrid">图谱优先</option><option value="mix">混合检索</option>
          <option v-if="['global','local'].includes(active.mode)" :value="active.mode">{{ active.mode }}</option>
        </select>
        <p v-if="['ready','paused'].includes(active.state)">单书与圆桌共用。指定页码、章节概述及图谱无结果时优先查原书。</p>
        <p v-if="active.state==='building'">{{ label(active) }} · 每 4 秒同步</p>
        <a :href="'/books/'+active.id+'/processing'">查看知识加工 ↗</a>
      </template>
    </aside>
    <section>
      <div v-if="tasks.length" class="jobs">
        <GraphProgress v-for="task in tasks" :key="task.id" :id="task.id" :title="task.title" :progress="task.progress" @changed="refresh()"/>
      </div>
      <div v-if="nodes.length || data.truncated" class="search">
        <input v-model="filter" placeholder="查找人物、概念或机构" aria-label="搜索实体">
        <select v-model="category" aria-label="实体类型"><option value="">全部类型</option><option v-for="t in new Set(nodes.map(n=>n.type))" :key="t">{{ t }}</option></select>
        <button v-if="filter.trim()" :disabled="busy" @click="refresh('',filter.trim())">向图谱查询</button>
      </div>
      <div v-if="nodes.length" class="strip">
        <button v-for="n in matches.slice(0,40)" :key="n.id" :aria-pressed="center?.id===n.id" @click="current=n.id">{{ n.id }}</button>
      </div>
      <div v-if="!tasks.length || nodes.length" class="sky">
        <svg v-if="center" ref="canvas" viewBox="-400 -320 800 640" @wheel.prevent="scale($event.deltaY<0?1.12:0.89)"
          @pointerdown="begin($event)" @pointermove="move" @pointerup="end" @pointercancel="drag=null">
          <g :transform="'translate('+offset.x+' '+offset.y+') scale('+zoom+')'">
            <circle v-for="r in [105,195,285]" :key="r" :r="r" class="orbit"/>
            <g v-for="(s,i) in satellites" :key="s.id" class="star" @pointerdown.stop="begin($event,i)">
              <line :x2="s.x" :y2="s.y"/><line class="flow" :x2="s.x" :y2="s.y"/>
              <g :transform="'translate('+s.x+' '+s.y+')'">
                <title>{{ s.id }} · {{ s.label }}</title>
                <circle r="16"/><circle r="5" class="dot"/><text y="40">{{ compact(s.id) }}</text>
              </g>
            </g>
            <circle r="48" class="glow"/><circle r="34" class="sun"/><text y="6">{{ compact(center.id) }}</text>
          </g>
        </svg>
        <div v-else class="empty">
          <svg viewBox="0 0 200 120" aria-hidden="true"><path d="M23 88 68 22 101 76 166 32 177 95 101 76Z M68 22 166 32"/>
            <circle v-for="[x,y] in [[23,88],[68,22],[101,76],[166,32],[177,95]]" :key="x" :cx="x" :cy="y" :r="x===101?10:5"/></svg>
          <h2>{{ busy?'正在读取图谱':nodes.length?'没有匹配的实体':active?.title || '从一本书开始' }}</h2>
          <template v-if="active && ['idle','failed','stale'].includes(active.state)">
            <p>建图会将本书切片发送给图谱服务及配置的模型，可能产生费用。之后的问题也会用于图谱检索。</p>
            <button :disabled="busy" @click="refresh('start')">发送切片并建图</button>
          </template>
          <p v-else>{{ nodes.length?'试试其他关键词或实体类型。':active?status[active.state]+' · 可刷新图谱或在知识加工中查看进度。':data.books.length?'选择书架中已上架的书，构建人物、概念与观点之间的联系。':'请先在书架添加并上架书籍。' }}</p>
          <a v-if="!data.books.length" href="/">返回书架</a>
        </div>
        <div v-if="center" class="tools"><button @click="scale(.8)" aria-label="缩小">−</button><button @click="reset">复位</button><button @click="scale(1.25)" aria-label="放大">＋</button></div>
      </div>
      <small v-if="center">{{ data.truncated?'图谱已截取部分节点，可按名称查询。':'' }}点击节点切换中心，拖动调整位置，滚轮缩放。画布展示最多 16 个相邻实体。</small>
    </section>
    <aside>
      <template v-if="!center && tasks.length">
        <h2>建图流程</h2>
        <div class="guide" v-for="(item,i) in [['解析书籍','沿用原文切片与 PDF 页码，超长片段会拆分。'],['提取实体与关系','逐段识别人物、概念和它们之间的联系。'],['合并与写入','合并重复实体，保存图谱与向量索引。'],['探索图谱','完成后自动加载，可选择节点查看原文。']]" :key="i">
          <b>{{ item[0] }}</b><p>{{ item[1] }}</p>
        </div>
      </template>
      <h2 v-else>实体详情</h2>
      <template v-if="center">
        <small>{{ center.type }}</small><h3>{{ center.id }}</h3>
        <p v-if="center.description">{{ center.description }}</p>
        <h2>关联实体 · {{ links.length }}</h2>
        <button v-for="e in links" :key="e.id" class="book" @click="current=e.id">{{ e.id }}<small>{{ e.label }}</small></button>
        <h2>书中出处</h2>
        <article v-for="b in sources" :key="b.id">
          <strong>{{ b.title }}</strong>
          <p v-if="!b.hits.length">{{ b.failed?'原文读取失败':'未找到同名原文，暂不标注页码。' }}</p>
          <p v-for="hit in b.hits" :key="hit.title+hit.text"><small>{{ hit.chunk ? '原文切片 '+hit.chunk : '同名检索' }}</small><br>{{ hit.text }} <a :href="'/api/books/'+b.id+'/pdf#page='+hit.pages[0]" target="_blank" rel="noopener">{{ pageLabel(hit.pages) }} ↗</a></p>
          <a :href="'/books/'+b.id+'#entity='+encodeURIComponent(center.id)">围绕此实体提问 →</a>
        </article>
      </template>
      <p v-else-if="!tasks.length">选择实体，查看关系、关联书籍和原文所在的 PDF 页码。</p>
    </aside>
  </div>
</main>
</template>

<style scoped>
.atlas{max-width:1800px;margin:auto;padding:clamp(12px,2vw,36px);color:var(--ink)}
:global(.atlas-page .topbar-inner){gap:10px 16px;flex-wrap:wrap;height:auto;min-height:72px;padding-block:10px}
:global(.atlas-page .bookmark-nav){gap:12px}
@media(max-width:680px){
  :global(.atlas-page .topbar-inner){min-height:61px;padding-block:8px}
  :global(.atlas-page .bookmark-nav){gap:8px}
}
.atlas>header,.search,.strip,.tools{display:flex;align-items:center;gap:10px}
.atlas>header{margin-bottom:20px;flex-wrap:wrap}
h1,h2,h3{font-family:var(--serif);margin:0}
h1{font-size:1.9rem}h2{font-size:1.1rem;margin:1.4rem 0 .8rem}h2:first-child{margin-top:0}
h3{font-size:1.65rem;margin:.4em 0}
.atlas>header button{margin-left:auto}
.atlas>header span,small,p{color:var(--muted);font-size:.86rem;line-height:1.75}
.layout{display:grid;grid-template-columns:minmax(200px,18%) minmax(0,1fr) minmax(260px,24%);background:var(--white);border:1px solid var(--line);border-radius:20px;overflow:hidden}
aside,section{min-width:0;padding:18px;overflow-wrap:anywhere}
aside{max-height:78vh;overflow:auto}
section{border-inline:1px solid var(--line);display:flex;flex-direction:column;gap:12px}
button,input,select{font:inherit;font-size:.9rem;cursor:pointer;background:var(--white);color:var(--ink);border:1px solid var(--line);border-radius:9px;padding:9px 12px;max-width:100%}
button:hover,button[aria-pressed=true]{background:var(--tint);border-color:var(--accent);color:var(--accent)}
.book{display:block;text-align:left;width:100%;margin-bottom:6px;border-color:transparent}
.book small{display:block}
input{flex:1;min-width:100px;cursor:text}
.search{flex-wrap:wrap}
.strip{overflow-x:auto;padding-bottom:5px}
.strip button{flex:none;white-space:nowrap}
.sky{position:relative;flex:1;min-height:460px;display:grid;place-items:center;isolation:isolate;border-radius:15px;background:radial-gradient(ellipse at center,var(--read-glow),var(--read-cover) 77%);color:var(--read-cover-text);overflow:hidden}
.sky:before{content:'';position:absolute;inset:0;z-index:-1;background:radial-gradient(var(--read-cover-line) 1px,transparent 1px) 0 0/21px 21px}
.sky>svg{position:absolute;width:100%;height:100%;touch-action:none;cursor:grab;user-select:none}
.orbit,path,line{stroke:var(--read-cover-line);fill:none}
.orbit{stroke:color-mix(in srgb,var(--read-trim) 18%,transparent);stroke-dasharray:3 7}
.flow{stroke:var(--read-trim);stroke-width:2;stroke-dasharray:5 85;animation:travel 5s linear infinite}
@keyframes travel{to{stroke-dashoffset:-180}}
.star{cursor:pointer}
.star circle,.empty circle{fill:var(--read-cover);stroke:var(--read-trim);stroke-width:2}
.star .dot,.star:hover circle,.empty circle:nth-child(4),.sun{fill:var(--read-trim);stroke:var(--read-cover-text);filter:drop-shadow(0 0 9px var(--read-cover-line))}
.glow{fill:color-mix(in srgb,var(--read-trim) 14%,transparent);stroke:var(--read-cover-line)}
text{font:bold 17px var(--sans);fill:var(--read-cover-text);stroke:var(--read-cover);stroke-width:5;paint-order:stroke;text-anchor:middle}
.tools{position:absolute;bottom:12px;right:12px;gap:4px}
.empty{text-align:center;max-width:390px;padding:24px}
.empty p,.empty a{color:var(--read-cover-muted)}
.empty svg{width:180px}
.empty button{color:var(--read-cover);background:var(--read-trim);border:none;font-weight:700}
article{border-top:1px solid var(--line);padding-block:15px}
article a,aside a{font-size:.88rem}
[role=alert]{color:var(--read-danger)}
.jobs{display:grid;align-content:center;gap:18px;flex:1;min-height:420px;padding:clamp(14px,3vw,54px);border-radius:16px;background:radial-gradient(circle at 25% 10%,var(--read-glow),transparent 60%),repeating-radial-gradient(ellipse at 96% 90%,transparent 0 24px,color-mix(in srgb,var(--read-trim) 9%,transparent) 25px 26px),var(--read-cover)}
.guide{padding:5px 0 12px 18px;margin-left:6px;border-left:1px solid var(--line);position:relative}
.guide:before{content:'';position:absolute;left:-5px;top:10px;width:9px;height:9px;background:var(--accent);border-radius:50%}
.guide p{margin:5px 0 14px}
.book[aria-pressed=true] small{color:var(--accent)}
@media(max-width:1050px){.layout{grid-template-columns:210px 1fr}aside:last-child{grid-column:1/-1;border-top:1px solid var(--line)}}
@media(max-width:730px){.layout{display:block}aside:first-child{max-height:280px}.sky{min-height:340px}section{padding:8px}aside:last-child{max-height:none}}
@media(prefers-reduced-motion:reduce){.flow{animation:none}}
</style>
