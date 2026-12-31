<script setup>
import GraphProgress from '../../shared/GraphProgress.vue';
const progress = ref(null);
import { ref, onMounted, onBeforeUnmount } from 'vue';
import { fetchJson } from '../../shared/http.js';

const emit = defineEmits(['state']);
const props = defineProps({ submissionFailed:Boolean, autoStart: Boolean, endpoint: { type: String, required: true } });
const state = ref('');
const mode = ref('');
const busy = ref(false);
const error = ref('');
const labels = {
  disabled: '未配置服务', idle: '尚未建图', building: '建图任务',
  ready: '已启用', paused: '已暂停', stale: '索引已过期', failed: '建图失败',
};
const controller = new AbortController();
let timer;
async function update(action) {
  clearTimeout(timer);
  busy.value = true;
  error.value = '';
  try {
    const data = await fetchJson(props.endpoint + '/graph/' + action, {
      method: 'POST', signal: controller.signal, headers: { 'X-Book-Graph': '1' },
    });
    progress.value = data.progress;
    state.value = data.state;
    emit('state',['interrupted','suspended','pausing','resuming'].includes(progress.value?.stage)?progress.value.stage:state.value);
    mode.value = data.mode;
    if (data.state === 'building') timer = setTimeout(() => update('status'), 5000);
  } catch (e) {
    if (!controller.signal.aborted) {
      emit('state','offline');
      error.value = e.message;
      if (state.value==='building') {
        progress.value={...progress.value,stage:'unavailable'};
        timer=setTimeout(()=>update('status'),5000);
      }
    }
  } finally {
    busy.value = false;
  }
}
onMounted(() => update(props.autoStart ? 'start' : 'status'));
onBeforeUnmount(() => { clearTimeout(timer); controller.abort(); });
</script>

<template>
  <section class="workshop-results graph-panel">
    <header>
      <h2>知识图谱</h2>
      <span role="status">{{ labels[state] }}{{ state === 'ready' ? ' · ' + ({mix:'混合检索',hybrid:'图谱优先'}[mode] || '图谱检索') : '' }}</span>
      <a :href="'/atlas?book=' + endpoint.split('/').pop()">浏览图谱与检索设置 ↗</a>
    </header>
    <p v-if="submissionFailed && ['idle','stale','failed'].includes(state)" role="alert">图谱提交失败，原文问答仍可用。可在下方重新提交。</p>
    <GraphProgress v-if="state==='building'" :progress="progress" :endpoint="endpoint" @changed="update('status')"/>
    <p v-if="error" role="alert" class="workshop-alert">{{ error }}</p>
    <p v-else-if="state === 'disabled'" class="workshop-note">
      图谱服务尚未配置，仍可使用原文问答。
    </p>

    <p v-else-if="state === 'ready'" class="workshop-note">
      单书问答与圆桌会结合图谱查找相关段落。指定页码和章节概述优先查原书。
    </p>
    <p v-else-if="state && state!=='building'" class="workshop-note">
      建图会将全书切片发送到配置的图谱服务，启用后还会发送检索问题，可能产生模型费用。暂停不会删除服务端数据。
    </p>
    <button v-if="error" class="workshop-small-action" :disabled="busy" @click="update('status')">刷新状态</button>
    <button v-else-if="state === 'ready'" class="workshop-small-action" :disabled="busy" @click="update('stop')">暂停图谱检索</button>
    <button v-else-if="['idle','stale','paused','failed'].includes(state)" class="workshop-small-action"
            :disabled="busy" @click="update('start')">
      {{ busy ? '正在提交…' : state === 'paused' ? '恢复图谱检索' : '发送切片并建图' }}
    </button>
  </section>
</template>

<style scoped>
.graph-panel { display: grid; gap: 12px; justify-items: start; }
.graph-panel header { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.graph-panel header span { padding: 4px 12px; border: 1px solid currentColor; border-radius: 20px; font-size: .85rem; }
.graph-panel header span:empty { display: none; }
</style>
