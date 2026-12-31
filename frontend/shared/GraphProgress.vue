<script setup>
import { computed, ref, onMounted, onBeforeUnmount } from 'vue';
import { fetchJson } from './http.js';
const props = defineProps({ progress:Object, title:String, id:String, endpoint:String });
const emit = defineEmits(['changed']);
const sending = ref(false);
const problem = ref('');
const confirming = ref('');
const pending = computed(()=>['pausing','resuming'].includes(p.value.stage));
const action = computed(()=>interrupted.value ? 'resume-build' : 'pause-build');
const stageLabel = computed(()=>({pausing:'正在暂停', suspended:'建图已暂停', resuming:'正在恢复',
  interrupted:'建图已中断',unavailable:'进度暂不可用'})[p.value.stage] || '正在建图');
async function submit(){
  if(sending.value || confirming.value!==action.value)return;
  sending.value=true;
  problem.value='';
  try {
    const base=props.endpoint || '/api/books/'+props.id;
    await fetchJson(base+'/graph/'+confirming.value,{method:'POST',headers:{'X-Book-Graph':'1','X-Graph-Scope':'workspace'}});
  } catch(e){problem.value=e.message;}
  finally {confirming.value='';sending.value=false;emit('changed');}
}
const phases = ['等待调度','解析与切片','提取实体与关系','合并与写入'];
const p = computed(()=>props.progress || {});
const phase = computed(()=>({queued:0,preparing:1,extracting:2,merging:3}[p.value.stage] ?? 0));
const interrupted = computed(()=>['interrupted','suspended'].includes(p.value.stage));
const offline = computed(()=>p.value.stage==='unavailable');
const measured = computed(()=>p.value.done!=null && p.value.total>0);
const pct = computed(()=>measured.value ? Number((100*p.value.done/p.value.total).toFixed(1)) : 0);
const now=ref(Date.now());
let timer;
onMounted(()=>{timer=setInterval(()=>now.value=Date.now(),1000);});
onBeforeUnmount(()=>clearInterval(timer));
const elapsed=computed(()=>{
  const t=Math.max(0,Math.floor(now.value/1000-p.value.start));
  return Math.floor(t/60)+' 分 '+String(t%60).padStart(2,'0')+' 秒';
});
</script>
<template>
<div class="task" :class="{paused:interrupted||offline}">
  <div class="top"><span>知识图谱 · {{ stageLabel }}</span>
    <small v-if="!interrupted && !offline && !pending && p.start">已用时 {{ elapsed }}</small>
  </div>
  <h3 v-if="title">{{ title }}</h3>
  <div class="readout" role="status">
    <div><b v-if="pending">{{ stageLabel }}，等待后台确认</b><b v-else>{{ !measured && (interrupted||offline) ? '尚无可用的提取记录' : interrupted||offline?'上次确认的提取进度':phases[phase] }}</b>
      <div>{{ measured ? p.done+' / '+p.total+' 个片段' : p.total ? '共 '+p.total+' 个片段，等待进度回报' : '等待服务返回片段数' }}</div>
    </div>
    <strong v-if="measured">{{ pct }}<em>%</em></strong>
  </div>
  <progress v-if="measured || (!interrupted && !offline)" :value="measured?p.done:undefined" :max="p.total||1" aria-label="片段提取进度"></progress>
  <ol v-if="!interrupted && !offline && !pending"><li v-for="(name,i) in phases" :key="name" :class="{past:i<phase,current:i===phase}">{{ name }}</li></ol>
  <p v-if="pending">后台正在处理请求，可以离开本页。进度会自动更新。</p>
  <p v-else-if="interrupted">保留上次确认的进度。恢复时会尝试复用缓存，部分片段可能重新处理，进度按新一轮统计。</p>
  <p v-else-if="offline">暂时无法获取最新进度，正在自动重连。</p>
  <p v-else>提取完成后还需合并关系、写入索引。你可以离开本页，继续使用原文问答。</p>
  <div v-if="!pending && !offline && p.stage && p.stage!=='queued'" class="controls">
    <template v-if="confirming===action">
      <p role="alert">{{ interrupted?'将重试整个工作区内所有失败、中断和待处理的文档，可能产生模型费用。':'将停止整个工作区当前批次的建图任务，包括其他书籍。已完成的图谱不受影响，恢复时部分片段可能重算。' }}</p>
      <button :disabled="sending" @click="submit">{{ sending?'提交中…':interrupted?'确认恢复工作区任务':'确认暂停当前批次' }}</button>
      <button :disabled="sending" @click="confirming=''">取消</button>
    </template>
    <button v-else @click="confirming=action;problem=''">{{ interrupted?'恢复建图':'暂停建图' }} · 工作区</button>
  </div>
  <p v-if="problem" role="alert">{{ problem }}</p>
  <a v-if="id" :href="'/books/'+id">继续阅读与问答 →</a>
</div>
</template>
<style scoped>
.task{width:100%;box-sizing:border-box;padding:clamp(16px,2vw,30px);border-radius:16px;background:var(--white);color:var(--ink);text-align:left;--signal:var(--accent);font-size:.93rem;box-shadow:0 12px 42px #081f2926}
.paused{--signal:var(--read-danger)}
.top,.readout{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
.top span{color:var(--signal);font-weight:700}
.top span:before{content:'';display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:8px;background:currentColor;box-shadow:0 0 0 5px color-mix(in srgb,currentColor 12%,transparent)}
.task:not(.paused) span:before{animation:pulse 1.8s infinite}
@keyframes pulse{50%{opacity:.4}}
h3{font:700 1.55rem var(--serif);margin:18px 0 0}
.readout{margin:20px 0 10px;line-height:1.7}
strong{font:600 2.6rem var(--serif);color:var(--signal)}
em{font:normal 1rem var(--sans)}
progress{display:block;border:none;width:100%;height:10px;accent-color:var(--signal);border-radius:10px;overflow:hidden}
progress:determinate::-webkit-progress-bar{background:var(--tint)}
progress:determinate::-webkit-progress-value{background:var(--signal);transition:width .6s}
ol{list-style:none;display:flex;flex-wrap:wrap;gap:8px;padding:0;margin:15px 0;font-size:.8rem;color:var(--muted)}
li:before{content:'○ ';}li.past:before{content:'✓ '}.current:before{content:'● '}.past,.current{color:var(--accent);font-weight:700}
p,small{color:var(--muted);line-height:1.75;font-size:.88rem}
.controls{display:flex;flex-wrap:wrap;gap:10px;margin:14px 0}
.controls p{flex-basis:100%;margin:0}
.controls button{color:var(--read-accent);background:var(--read-tint);border:1px solid var(--read-binding);border-radius:9px;padding:9px 16px;cursor:pointer;font:inherit;font-weight:600}
.controls button:hover{background:var(--read-accent);color:var(--read-action-ink)}
[role=alert]{color:var(--read-danger)}
a{font-weight:700}
@media(prefers-reduced-motion:reduce){.task:not(.paused) span:before{animation:none}}
</style>
