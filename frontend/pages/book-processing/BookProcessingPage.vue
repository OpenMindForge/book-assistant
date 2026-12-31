<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue';
import GraphPanel from './GraphPanel.vue';
import BookHeader from '../../shared/BookHeader.vue';
import { isProcessing, processingFailed, processingLabel, processingSteps, reviewPagesHint, stepMeasurement } from '../../shared/book-processing.js';
import { fetchJson, jsonOptions } from '../../shared/http.js';

const bookId = window.location.pathname.split('/')[2];
const endpoint = `/api/books/${bookId}`;
const book = ref(null);
const options = reactive({});
const coverFailed = ref(false);
const pending = ref(false);
const publishing = ref(false);
const buildGraph = ref(false);
const mode = ref('basic');
const customGraph = ref(false);
const expanded = ref(false);
const graphState = ref('');
const modes = [
  ['basic','基础模式','生成原文索引，上架后即可问答'],
  ['smart','智能模式','上架后继续提取实体与关系'],
  ['custom','自定义','调整切片、导读卡片和图谱选项'],
];
const wantsGraph = computed(()=> mode.value==='smart' || (mode.value==='custom' && customGraph.value));
const folded = computed(()=> book.value?.can_read && !expanded.value && !failed.value && !running.value);
const graphLabel = computed(()=> {
  if (running.value) return wantsGraph.value ? '待上架后启动' : '未选择';
  if (book.value?.graph_queue==='pending') return '提交中';
  return ({ready:'已完成',building:'构建中',paused:'已暂停',failed:'可重试',stale:'待更新',disabled:'未配置',suspended:'建图已暂停',pausing:'正在暂停',resuming:'正在恢复',interrupted:'已中断',offline:'连接异常'})[graphState.value] ||
    (book.value?.graph_queue==='failed'?'提交失败':wantsGraph.value?'待构建':'可选');
});
const readerAction = ref(null);
const loadError = ref('');
const submitError = ref('');
const publicationError = ref('');
const lifetime = new AbortController();
let timer;
let readVersion = 0;

const strategies = [
  { value: 'semantic', text: '按章节和段落', help: '按章节聚合相邻段落，长段落完整保留。' },
  { value: 'page', text: '按 PDF 页', help: '片段最多覆盖一页，长文本优先在句末断开。' },
  { value: 'paragraph', text: '逐段切分', help: '每个提取到的正文段落单独成片。' },
];
const files = {
  text: ['结构化全文', 'Markdown'], chunks: ['原文切片', 'JSONL'], chunk_excel: ['切片表格', 'Excel'],
  cards: ['知识卡片', 'Markdown'], card_excel: ['卡片表格', 'Excel'], report: ['质检报告', 'Markdown'],
};
const stepLabels = { done: '已完成', active: '处理中', failed: '失败', skipped: '已跳过', waiting: '等待', unrecorded: '未记录' };
const count = new Intl.NumberFormat('zh-CN');
const back = computed(() => book.value && !book.value.published ? `/?shelf=${book.value.shelf_state}` : '/');
const running = computed(() => isProcessing(book.value));
const failed = computed(() => processingFailed(book.value));
const done = computed(() => book.value?.status === 'ready' && !failed.value && Boolean(book.value.artifacts.report));
const readable = computed(() => book.value?.can_read && book.value.published);
const canPublish = computed(() => book.value?.shelf_state === 'pending' && book.value.can_publish);
const selected = computed(() => strategies.find(item => item.value === options.strategy));
const measurement = computed(() => book.value && stepMeasurement(book.value));
const downloads = computed(() => Object.entries(book.value?.artifacts || {})
  .filter(([key]) => key in files)
  .map(([key, url]) => ({ key, url, title: files[key][0], format: files[key][1] })));
const processState = computed(() => {
  if (failed.value) return 'failed';
  if (running.value) return book.value.status;
  if (done.value) return 'done';
  return book.value?.can_read ? 'indexed' : 'waiting';
});
const states = {
  failed: ['加工失败', '可在检查切片设置后重新提交。'],
  queued: ['已排队', '可以返回书架，后台会继续处理。'],
  processing: ['加工中', '进度随后台处理自动更新。'],
  done: ['加工完成', '已生成的文件可在下方下载。'],
  indexed: ['已有问答索引', '重新加工后可在这里查看完整记录与成果。'],
  waiting: ['等待加工', 'PDF 已保存，确认设置后即可开始。'],
};
const steps = computed(() => {
  const current = processingSteps.findIndex(step => step.stages.includes(book.value?.stage));
  const savedOptions = running.value || failed.value || done.value;
  const cards = savedOptions ? book.value.processing_options.cards : options.cards;
  return processingSteps.map((step, index) => {
    let state = 'waiting';
    if (processState.value === 'indexed') state = 'unrecorded';
    else if (step.key === 'cards' && !cards) state = 'skipped';
    else if (done.value || ((running.value || failed.value) && index < current)) state = 'done';
    else if (index === current) state = failed.value ? 'failed' : running.value ? 'active' : 'waiting';
    return { ...step, state, label: stepLabels[state] };
  });
});

function updateBook(data) {
  if (!book.value || isProcessing(book.value) || isProcessing(data)) Object.assign(options, data.processing_options);
  if (!book.value || isProcessing(data)) {
    const saved = data.processing_options;
    mode.value = saved.mode && saved.mode!=='manual' ? saved.mode : data.graph_available && !data.can_read ? 'smart' : 'basic';
    customGraph.value = Boolean(saved.include_graph);
  }
  if (isProcessing(data) || isProcessing(book.value || {})) expanded.value=false;
  book.value = data;
  document.title = `${data.title} · 知识加工 · 书页问答`;
  if (isProcessing(data) || data.graph_queue==='pending') timer = setTimeout(refresh, 900);
}

async function refresh() {
  clearTimeout(timer);
  if (publishing.value) return;
  const version = ++readVersion;
  try {
    const data = await fetchJson(endpoint, { signal: lifetime.signal, cache: 'no-store' }, '无法读取书籍，请重试。');
    if (version !== readVersion) return;
    loadError.value = '';
    updateBook(data);
  } catch (error) {
    if (lifetime.signal.aborted || version !== readVersion) return;
    loadError.value = error instanceof TypeError ? '书架暂时无法连接，请重试。' : error.message;
    if (running.value || book.value?.graph_queue==='pending') timer = setTimeout(refresh, 2400);
  }
}

async function start() {
  if (pending.value || publishing.value || running.value || !book.value) return;
  submitError.value = '';
  if (mode.value!=='custom') Object.assign(options,book.value.processing_options);
  const { strategy, min_chars, max_chars, clean_margins, cards } = options;
  const invalid = (value, min, max) => !Number.isInteger(value) || value < min || value > max;
  if (strategy !== 'paragraph' && invalid(max_chars, 160, 2500)) {
    submitError.value = '最长字数应为 160 至 2500 的整数。';
    return;
  }
  if (strategy === 'semantic' && invalid(min_chars, 80, 1500)) {
    submitError.value = '最短字数应为 80 至 1500 的整数。';
    return;
  }
  if (strategy === 'semantic' && min_chars > max_chars) {
    submitError.value = '最短长度不能大于目标上限。';
    return;
  }
  pending.value = true;
  try {
    const settings = { mode:mode.value, include_graph:wantsGraph.value };
    if (mode.value==='custom') {
      Object.assign(settings, {strategy, clean_margins, cards});
      if (strategy !== 'paragraph') settings.max_chars = max_chars;
      if (strategy === 'semantic') settings.min_chars = min_chars;
    }
    const data = await fetchJson(`${endpoint}/processing`, jsonOptions('POST', settings, lifetime.signal),
      '无法开始加工，请检查设置后重试。');
    loadError.value = '';
    updateBook({ ...book.value, ...data });
  } catch (error) {
    if (lifetime.signal.aborted) return;
    submitError.value = error instanceof TypeError ? '无法确认提交结果，正在核对当前状态。' : error.message;
    await refresh();
    if (running.value) submitError.value = '';
  } finally {
    pending.value = false;
  }
}

async function publish() {
  if (!canPublish.value || pending.value || publishing.value) return;
  clearTimeout(timer);
  readVersion++;
  publishing.value = true;
  publicationError.value = '';
  let uncertain = false;
  try {
    const data = await fetchJson(`${endpoint}/publication`, jsonOptions('PUT', { published: true }, lifetime.signal),
      '未能上架书籍，请重试。');
    loadError.value = '';
    updateBook({ ...book.value, ...data });
  } catch (error) {
    if (lifetime.signal.aborted) return;
    uncertain = error instanceof TypeError;
    publicationError.value = uncertain ? '无法确认上架结果，正在核对当前状态。' : error.message;
  } finally {
    publishing.value = false;
  }
  if (publicationError.value) {
    await refresh();
    if (book.value.published) publicationError.value = '';
    else if (uncertain && !loadError.value) {
      publicationError.value = '这本书仍在待上架区，请重试。';
    }
  }
  if (readable.value) {
    await nextTick();
    readerAction.value?.focus();
  }
}

onMounted(refresh);
onBeforeUnmount(() => { clearTimeout(timer); lifetime.abort(); });
</script>

<template>
  <BookHeader>
    <nav class="bookmark-nav" aria-label="快捷导航"><a class="bookmark-link" :href="back">返回书架</a></nav>
  </BookHeader>
  <main class="workshop">
    <template v-if="book">
      <header class="workshop-hero" aria-labelledby="workshop-title">
        <div class="workshop-identity">
          <p class="workshop-subject">知识加工</p>
          <h1 id="workshop-title">{{ book.title }}</h1>
          <p v-if="book.author || book.pages_total" class="workshop-byline">
            {{ [book.author, book.pages_total ? `${count.format(book.pages_total)} 页` : ''].filter(Boolean).join(' · ') }}
          </p>
          <div class="workshop-hero-actions">
            <a :href="book.pdf_url" target="_blank" rel="noopener" class="workshop-small-action">打开原书 <span aria-hidden="true">↗</span></a>
            <a v-if="readable" ref="readerAction" :href="book.reader_url" class="workshop-small-action workshop-read-action">开始问答 <span aria-hidden="true">↗</span></a>
          </div>
        </div>
        <div class="workshop-book-stage" :class="{ 'workshop-scanning': book.status === 'processing' }" aria-hidden="true">
          <div class="workshop-book">
            <img v-if="book.cover_url && !coverFailed" :src="book.cover_url" alt="" @error="coverFailed = true">
            <strong v-else>{{ book.title }}</strong>
          </div>
        </div>
      </header>

      <p v-if="loadError" class="workshop-alert" role="alert">{{ loadError }}<span v-if="running"> 将继续尝试刷新进度。</span></p>
      <ol class="knowledge-flow" aria-label="知识加工流程">
        <li v-for="([title,state],i) in [
          ['解析与切片',running ? '处理中' : book.can_read ? '已完成' : failed ? '需重试' : '待开始'],
          ['原文索引',book.can_read ? count.format(book.passages)+' 条切片' : '等待校验'],
          ['上架问答',readable ? '已启用' : book.shelf_state==='unlisted' ? '已下架' : '校验后上架'],
          ['知识图谱',graphLabel]
        ]" :key="title">
          <span>{{ i+1 }}</span><div><b>{{ title }}</b><small>{{ state }}</small></div>
        </li>
      </ol>
      <div v-if="folded" class="knowledge-summary">
        <div><b>基础知识加工已完成</b><p class="workshop-note">原文切片已关联 PDF 页码，可直接用于问答和建图。</p></div>
        <button class="workshop-small-action" :disabled="book.graph_queue==='pending'" @click="expanded=true">查看加工设置与记录 ↓</button>
      </div>
      <div v-show="!folded || canPublish" class="workshop-layout" :class="{'summary-only':folded}">
        <form v-show="!folded" class="workshop-config" novalidate @submit.prevent="start">
          <fieldset :disabled="running || pending || publishing">
            <legend>选择加工模式</legend>
            <div class="knowledge-modes">
              <label v-for="[id,title,hint] in modes" :key="id" :class="{chosen:mode===id}">
                <input type="radio" name="mode" v-model="mode" :value="id" :disabled="id==='smart' && !book.graph_available">
                <span><b>{{ title }}</b><small>{{ id==='smart' && !book.graph_available?'图谱服务尚未配置':hint }}</small></span>
              </label>
            </div>
            <template v-if="mode==='custom'">
            <label class="workshop-field">切片方式
              <select v-model="options.strategy" aria-describedby="workshop-strategy-help">
                <option v-for="item in strategies" :key="item.value" :value="item.value">{{ item.text }}</option>
              </select>
            </label>
            <p id="workshop-strategy-help" class="workshop-note">{{ selected?.help }}</p>
            <div v-if="options.strategy !== 'paragraph'" class="workshop-lengths">
              <label v-if="options.strategy === 'semantic'" class="workshop-field">目标最短字数
                <input v-model.number="options.min_chars" required type="number" min="80" max="1500">
              </label>
              <label class="workshop-field">{{ options.strategy === 'page' ? '单片字数上限' : '目标最长字数' }}
                <input v-model.number="options.max_chars" required type="number" min="160" max="2500">
              </label>
            </div>
            <div class="workshop-checks">
              <label><input v-model="options.clean_margins" type="checkbox"> 清理重复页眉、页脚与孤立页码</label>
              <label><input v-model="options.cards" type="checkbox"> 生成原文导读卡片</label>
              <label><input v-model="customGraph" type="checkbox" :disabled="!book.graph_available"> 构建知识图谱</label>
            </div>
            </template>
          </fieldset>
          <p class="workshop-note">{{ book.shelf_state==='unlisted'?'此书已下架，加工完成后仍保持下架。':'校验通过后自动上架，可离开页面。' }}</p>
          <p v-if="wantsGraph" class="workshop-note">建图会把全书切片发送给图谱服务和配置的模型，后续问题也会用于检索，可能产生费用。</p>
          <p v-if="!running && !book.can_read" class="workshop-note">扫描页会使用已配置的 OCR。使用默认 OCR 时，会发送需要识别的单页图像。</p>
          <p v-if="submitError" class="workshop-alert" role="alert">{{ submitError }}</p>
          <div class="workshop-submit">
            <button v-if="book.can_read && !running && !failed" type="button" class="workshop-small-action" @click="expanded=false">收起设置</button>
            <a v-if="running" class="workshop-small-action" :href="back">返回书架</a>
            <button v-else type="submit" class="send" :class="canPublish ? 'workshop-small-action' : 'workshop-start'" :disabled="pending || publishing">
              {{ pending ? '正在提交…' : failed ? '重试加工' : book.can_read ? '重新加工' : '开始加工' }}
            </button>
          </div>
        </form>

        <section class="workshop-progress" aria-labelledby="workshop-progress-title">
          <header class="workshop-progress-head">
            <h2 id="workshop-progress-title">基础加工进度</h2>
            <span class="workshop-state" :data-state="processState" role="status">{{ states[processState][0] }}</span>
          </header>
          <p class="workshop-note">{{ done && canPublish ? '切片和索引已通过校验，可以上架并开始问答。' : states[processState][1] }}</p>
          <label v-if="canPublish" class="workshop-note">
            <input type="checkbox" v-model="buildGraph" :disabled="publishing">
            上架后自动建图（全书切片将发送到图谱服务及其模型，可能产生费用）
          </label>
          <div v-if="canPublish" class="workshop-submit">
            <button type="button" class="send workshop-start" :disabled="pending || publishing" @click="publish">
              {{ publishing ? '正在上架…' : '上架并启用问答' }}
            </button>
          </div>
          <p v-if="publicationError" class="workshop-alert" role="alert">{{ publicationError }}</p>
          <ol v-if="processState!=='indexed' && !folded" class="workshop-steps" role="list">
            <li v-for="(step, index) in steps" :key="step.key" :data-state="step.state"
              :aria-current="step.state === 'active' ? 'step' : undefined">
              <span class="workshop-step-tab" aria-hidden="true">{{ step.state === 'done' ? '✓' : index + 1 }}</span>
              <div class="workshop-step-body">
                <div class="workshop-step-title"><strong>{{ step.name }}</strong><span>{{ step.label }}</span></div>
                <template v-if="step.state === 'active'">
                  <p class="workshop-note">{{ processingLabel(book) }}</p>
                  <div class="workshop-measure">
                    <progress :aria-label="step.name" :max="measurement?.total" :value="measurement?.done"></progress>
                    <span v-if="measurement">{{ count.format(measurement.done) }} / {{ count.format(measurement.total) }} {{ measurement.unit }}</span>
                  </div>
                </template>
              </div>
            </li>
          </ol>
          <p v-if="failed && book.error" class="workshop-alert" role="alert">{{ book.error }}</p>
          <p v-if="book.review_pages.length && !downloads.length" class="workshop-note">{{ reviewPagesHint }}</p>
        </section>
      </div>

      <p v-if="book.graph_queue==='pending'" class="workshop-note" role="status">基础索引已就绪，正在提交图谱任务，可以先开始问答。</p>
      <GraphPanel v-else-if="readable && !running" :auto-start="buildGraph" :endpoint="endpoint"
        :submission-failed="book.graph_queue==='failed'" @state="graphState=$event" />
      <section v-if="downloads.length" class="workshop-results" aria-labelledby="workshop-results-title">
        <header>
          <h2 id="workshop-results-title">{{ running || failed ? '上次完成的成果' : '加工成果' }}</h2>
          <p v-if="book.passages" class="workshop-note">
            {{ readable ? '已入库' : '已生成' }} {{ count.format(book.passages) }} 条切片<span v-if="book.review_pages.length"> · {{ count.format(book.review_pages.length) }} 页待补录</span>
          </p>
          <p v-if="book.review_pages.length" class="workshop-note">{{ reviewPagesHint }}</p>
        </header>
        <ul class="workshop-downloads" role="list">
          <li v-for="file in downloads" :key="file.key">
            <a :href="file.url" download>
              <span><strong>{{ file.title }}</strong><small>{{ file.format }}</small></span>
              <span class="workshop-download-icon" aria-hidden="true">↓</span>
            </a>
          </li>
        </ul>
      </section>
    </template>
    <section v-else class="workshop-loading" aria-labelledby="workshop-title">
      <h1 id="workshop-title">知识加工</h1>
      <p v-if="loadError" class="workshop-alert" role="alert">{{ loadError }}</p>
      <p v-else class="workshop-note" role="status">正在读取书籍…</p>
      <button v-if="loadError" type="button" class="workshop-small-action" @click="refresh">重新读取</button>
    </section>
  </main>
</template>
