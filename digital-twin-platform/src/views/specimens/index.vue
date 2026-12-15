<template>
  <div class="md-page">
    <header class="md-head">
      <h2>诊断模型</h2>
      <div class="head-actions">
        <el-button size="small" icon="el-icon-refresh" @click="load">刷新</el-button>
        <el-button size="small" type="primary" icon="el-icon-cpu" :disabled="running" @click="openTrain">训练模型</el-button>
      </div>
    </header>

    <div v-if="running" class="job-bar">
      <i class="el-icon-loading" />
      <span>正在训练：{{ job.message }}</span>
      <span class="job-track"><span :style="{ width: jobPercent + '%' }" /></span>
      <span class="job-pct">{{ jobPercent }}%</span>
    </div>
    <el-alert v-else-if="job && job.state === 'failed'" type="error" :closable="false" show-icon class="job-alert"
              :title="`训练未完成：${job.message}`" />

    <div v-loading="loading" class="md-body">
      <nav class="rail" aria-label="诊断模型">
        <div class="rail-title">模型</div>
        <div :class="['rail-item', 'model', meta ? 'ok' : 'pending']">
          <span class="rail-name">{{ info.name || '标准试验台诊断模型' }}</span>
          <span class="rail-meta">
            <i class="dot" />
            <template v-if="meta">运行中 · v{{ meta.version }}</template>
            <template v-else>未训练</template>
          </span>
        </div>
        <div class="rail-title">内容</div>
        <button v-for="s in SECTIONS" :key="s.id" type="button" :class="['rail-item', 'nav', { active: section === s.id }]"
                @click="go(s.id)">
          <i :class="s.icon" /><span>{{ s.label }}</span>
          <b v-if="s.id === 'versions' && versions.length" class="count">{{ versions.length }}</b>
        </button>
      </nav>

      <section class="sheet">
        <!-- 概况 -->
        <div ref="overview" class="block">
          <div class="sheet-head">
            <div class="title-block">
              <h3>{{ info.name || '标准试验台诊断模型' }}
                <el-tag v-if="meta" size="mini" type="success" effect="plain">运行中</el-tag>
                <el-tag v-else size="mini" type="info" effect="plain">未训练</el-tag>
              </h3>
            </div>
          </div>
          <dl v-if="meta" class="facts">
            <div class="fact"><dt>当前版本</dt><dd>v{{ meta.version }}</dd></div>
            <div class="fact wide"><dt>训练时间</dt><dd>{{ meta.created || '—' }}</dd></div>
            <div class="fact"><dt>训练样本</dt><dd>{{ meta.samples }} 个</dd></div>
            <div class="fact"><dt>供油温度范围</dt><dd>{{ range(meta.temperature_range, 1) }} ℃</dd></div>
            <div class="fact"><dt>流量范围</dt><dd>{{ range(meta.flow_range, 0) }} L/h</dd></div>
          </dl>
          <p v-else-if="!loading" class="empty">还没有可用的模型，请点击右上角“训练模型”。</p>
        </div>

        <!-- 信号 -->
        <div ref="signals" class="block">
          <h4 class="sub">使用的信号</h4>
          <div class="io">
            <div class="io-col">
              <div class="io-title"><i class="el-icon-download" /> 输入信号<span>{{ inputs.length }}</span></div>
              <div v-for="g in inputGroups" :key="g.name" class="io-group">
                <span class="io-group-name">{{ g.name }}</span>
                <span v-for="s in g.items" :key="s" class="sig">{{ s }}</span>
              </div>
            </div>
            <div class="io-arrow"><i class="el-icon-right" /></div>
            <div class="io-col out">
              <div class="io-title"><i class="el-icon-upload2" /> 诊断输出<span>{{ outputs.length }}</span></div>
              <div v-for="o in outputs" :key="o.column" class="out-row">
                <b>{{ o.label }}</b>
                <span class="vs">与采集值比较</span>
                <span class="sig strong">{{ o.column }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 模型详情 -->
        <div ref="details" class="block">
          <h4 class="sub">模型详情</h4>
          <p class="note">权重：该项变化一个单位（见“变化单位”）时，流量计读数相对齿轮流量计的变化。影响程度：该输入从训练范围下限变到上限时，预测值的变化。</p>
          <div v-for="o in outputs" :key="o.column" class="detail">
            <div class="detail-title"><b>{{ o.column }}</b><span class="muted">当前版本 v{{ meta && meta.version }}</span></div>
            <div v-if="o.details" class="detail-grid">
              <div>
                <div class="detail-sub">权重</div>
                <table class="dtbl">
                  <tr><th>项</th><th class="num">权重</th><th>变化单位</th><th>含义</th></tr>
                  <tr v-for="w in o.details.weights" :key="w.term">
                    <td class="nowrap">{{ termName(w.term) }}</td>
                    <td :class="['num', 'w', w.weight >= 0 ? 'pos' : 'neg']">{{ signed(w.weight) }}</td>
                    <td class="muted nowrap">{{ w.step || '—' }}</td>
                    <td class="muted">{{ w.meaning }}</td>
                  </tr>
                </table>
              </div>
              <div>
                <div class="detail-sub">各输入的影响程度</div>
                <table class="dtbl">
                  <tr><th>输入信号</th><th>训练范围</th><th class="num">影响</th><th>影响大小</th></tr>
                  <tr v-for="i in o.details.influence.filter(x => x.used)" :key="i.column">
                    <td class="nowrap">{{ display(i.column) }}</td>
                    <td class="muted nowrap">{{ fmtRange(i) }}</td>
                    <td :class="['num', 'w', i.effect >= 0 ? 'pos' : 'neg']">
                      {{ signed(i.effect) }}
                      <div v-if="i.effect_low_flow != null" class="flow-split">
                        小流量 {{ signed(i.effect_low_flow) }} · 大流量 {{ signed(i.effect_high_flow) }}
                      </div>
                    </td>
                    <td class="bar-cell"><span class="bar" :style="{ width: barWidth(o, i) }" /></td>
                  </tr>
                  <tr v-if="o.details.influence.some(x => !x.used)" class="off">
                    <td class="nowrap">未选入当前版本</td>
                    <td colspan="3">{{ o.details.influence.filter(x => !x.used).map(x => display(x.column)).join('、') }}</td>
                  </tr>
                </table>
              </div>
            </div>
          </div>
        </div>

        <!-- 训练数据 -->
        <div ref="data" class="block">
          <h4 class="sub">训练数据</h4>
          <template v-if="meta">
            <div class="dirs">
              <span v-for="d in meta.data_dirs || []" :key="d" class="badge" :title="d"><i class="el-icon-folder" /> {{ shortDir(d) }}</span>
            </div>
            <div v-if="meta.data_stats" class="stats">
              <div class="stat"><b>{{ meta.data_stats.files }}</b><span>数据文件</span></div>
              <div class="stat"><b>{{ meta.data_stats.duplicates }}</b><span>重复数据</span></div>
              <div v-if="meta.data_stats.collected != null" class="stat"><b>{{ meta.data_stats.collected }}</b><span>诊断正常的数据</span></div>
              <div class="stat"><b>{{ (meta.data_stats.rejected || 0) + (meta.data_stats.unreadable || 0) }}</b><span>不合格</span></div>
              <div class="stat main"><b>{{ meta.samples }}</b><span>参与训练</span></div>
            </div>
          </template>
          <div class="collected">
            <div class="col-text">
              <i class="el-icon-collection" />
              诊断正常的数据 <b>{{ collected.count || 0 }}</b> 个
              <span v-if="collected.last" class="muted">· 最近 {{ collected.last }}</span>
            </div>
            <el-button v-if="collected.count" type="text" size="small" @click="clear">清空</el-button>
          </div>
        </div>

        <!-- 版本记录 -->
        <div ref="versions" class="block">
          <h4 class="sub">版本记录</h4>
          <el-table :data="versions" size="small" class="tbl">
            <el-table-column label="版本" width="70">
              <template slot-scope="{ row }"><b>v{{ row.version }}</b></template>
            </el-table-column>
            <el-table-column label="状态" width="110">
              <template slot-scope="{ row }">
                <el-tag v-if="row.active" size="mini" type="success">启用中</el-tag>
                <el-tag v-else-if="row.comparison && !row.comparison.better" size="mini" type="warning">精度未提升</el-tag>
                <el-tag v-else size="mini" type="info">未启用</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="训练时间" width="200">
              <template slot-scope="{ row }">{{ row.created }}</template>
            </el-table-column>
            <el-table-column label="样本" width="70"><template slot-scope="{ row }">{{ row.samples }}</template></el-table-column>
            <el-table-column label="预测精度" width="210">
              <template slot-scope="{ row }">
                <span v-for="(v, k) in row.errors" :key="k" class="chip">{{ k.replace('流量1-2', '') }} ±{{ pct(v) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="训练数据" min-width="160" show-overflow-tooltip>
              <template slot-scope="{ row }">{{ (row.data_dirs || []).map(shortDir).join('、') }}</template>
            </el-table-column>
            <el-table-column label="" width="80" align="right">
              <template slot-scope="{ row }">
                <el-button v-if="!row.active" type="text" size="mini" @click="activate(row)">启用</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </section>
    </div>

    <el-dialog title="训练模型" :visible.sync="trainVisible" width="640px">
      <div class="dlg-label">训练数据目录</div>
      <ul class="dir-list">
        <li v-for="(d, i) in trainDirs" :key="d.text" :class="{ bad: d.error }">
          <i :class="d.checking ? 'el-icon-loading' : d.error ? 'el-icon-warning' : 'el-icon-folder'" />
          <div class="dir-main">
            <div class="dir-path" :title="d.path || d.text">{{ d.path || d.text }}</div>
            <div v-if="d.error" class="dir-err">{{ d.error }}</div>
          </div>
          <span v-if="d.files != null" class="dir-files">{{ d.files }} 个文件</span>
          <el-button type="text" icon="el-icon-close" class="dir-del" @click="trainDirs.splice(i, 1)" />
        </li>
        <li v-if="!trainDirs.length" class="dir-empty">未选择</li>
      </ul>
      <div class="dir-add">
        <el-input v-model="newDir" size="small" clearable placeholder="粘贴数据目录完整路径，如 D:\试验数据\正常数据" @keyup.enter.native="addDir" />
        <el-button size="small" icon="el-icon-plus" :disabled="!newDir.trim()" @click="addDir">添加</el-button>
      </div>
      <el-checkbox v-model="trainCollected" :disabled="!collected.count" class="dlg-check">
        加入诊断正常的数据（{{ collected.count || 0 }} 个）
      </el-checkbox>
      <span slot="footer">
        <el-button size="small" @click="trainVisible = false">取消</el-button>
        <el-button size="small" type="primary" :disabled="!canTrain" :loading="starting" @click="train">开始训练</el-button>
      </span>
    </el-dialog>
  </div>
</template>

<script>
import { getModel503, trainModel503, activateModel503, clearCollected, checkTrainDir } from '@/api/model503'
import { errorMessage } from '@/utils/request'

const SECTIONS = [
  { id: 'overview', label: '模型概况', icon: 'el-icon-data-board' },
  { id: 'signals', label: '使用的信号', icon: 'el-icon-connection' },
  { id: 'details', label: '模型详情', icon: 'el-icon-s-data' },
  { id: 'data', label: '训练数据', icon: 'el-icon-folder-opened' },
  { id: 'versions', label: '版本记录', icon: 'el-icon-time' }
]
// 信号显示名称
const DISPLAY = { '燃油密度': '油液密度', '回油质量流量2': '回油质量流量' }
const GROUPS = [
  { name: '流量', test: s => s.includes('流量') },
  { name: '温度', test: s => s.includes('温度') },
  { name: '压力', test: s => s.includes('压力') },
  { name: '油液', test: () => true }
]

export default {
  name: 'Model503',
  data() {
    return {
      SECTIONS, section: 'overview', loading: false, info: {}, versions: [], job: null, defaultDirs: [], collected: {},
      trainVisible: false, trainDirs: [], newDir: '', trainCollected: false, starting: false, timer: null
    }
  },
  computed: {
    meta() { return this.info.model || null },
    running() { return !!(this.job && this.job.state === 'running') },
    jobPercent() {
      const j = this.job || {}
      return j.total ? Math.round(100 * j.done / j.total) : 0
    },
    inputs() { return (this.info.inputs || []).map(i => DISPLAY[i.column] || i.column) },
    outputs() { return this.info.outputs || [] },
    inputGroups() {
      const left = this.inputs.slice()
      return GROUPS.map(g => {
        const items = left.filter(g.test)
        items.forEach(s => left.splice(left.indexOf(s), 1))
        return { name: g.name, items }
      }).filter(g => g.items.length)
    },
    canTrain() {
      const dirs = this.trainDirs
      if (dirs.some(d => d.checking || d.error)) return false
      return dirs.length > 0 || this.trainCollected
    },
    dirOptions() {
      return Array.from(new Set([...this.defaultDirs, ...((this.meta && this.meta.data_dirs) || [])]))
        .filter(d => !d.includes('自动收集'))
    }
  },
  created() { this.load() },
  beforeDestroy() { clearTimeout(this.timer) },
  methods: {
    async load() {
      clearTimeout(this.timer)
      const wasRunning = this.running
      this.loading = !wasRunning
      try {
        const st = await getModel503()
        this.info = st.model || {}
        this.versions = (st.versions || []).slice().sort((a, b) => b.version - a.version)
        this.job = st.job
        this.defaultDirs = st.default_dirs || []
        this.collected = st.collected || {}
        if (wasRunning && this.job && this.job.state === 'done') {
          this.$notify({
            title: '训练完成',
            message: this.job.activated ? `已启用 v${this.job.version}` : `v${this.job.version} 预测精度未提升，未启用，可在版本记录中手动启用`,
            type: this.job.activated ? 'success' : 'warning'
          })
        }
      } finally {
        this.loading = false
      }
      if (this.running) this.timer = setTimeout(this.load, 1500)
    },
    go(id) {
      this.section = id
      const el = this.$refs[id]
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
    },
    openTrain() {
      this.trainDirs = []
      this.newDir = ''
      this.dirOptions.forEach(d => this.checkDir(d, true))
      this.trainCollected = !!this.collected.count
      this.trainVisible = true
    },
    addDir() {
      const text = this.newDir.trim().replace(/^"|"$/g, '')
      if (!text) return
      if (!this.trainDirs.some(d => d.text === text || d.path === text)) this.checkDir(text)
      this.newDir = ''
    },
    async checkDir(text, quiet) {
      const row = { text, path: '', files: null, error: '', checking: true }
      this.trainDirs.push(row)
      try {
        const r = await checkTrainDir(text)
        if (this.trainDirs.some(d => d !== row && d.path === r.path)) {
          this.trainDirs.splice(this.trainDirs.indexOf(row), 1)
          return
        }
        Object.assign(row, { path: r.path, files: r.files })
      } catch (e) {
        if (quiet) this.trainDirs.splice(this.trainDirs.indexOf(row), 1)
        else row.error = errorMessage(e)
      } finally {
        row.checking = false
      }
    },
    async train() {
      this.starting = true
      try {
        this.job = await trainModel503(this.trainDirs.map(d => d.path), this.trainCollected)
        this.trainVisible = false
        this.load()
      } finally {
        this.starting = false
      }
    },
    async activate(row) {
      await this.$confirm(`启用 v${row.version}？之后的诊断将使用这个版本。`, '启用版本', { type: 'warning' })
      await activateModel503(row.version)
      this.$message.success(`已启用 v${row.version}`)
      this.load()
    },
    async clear() {
      await this.$confirm(`清空已收集的 ${this.collected.count} 个诊断正常的数据？已训练的版本不受影响。`, '清空', { type: 'warning' })
      const r = await clearCollected()
      this.$message.success(`已清空 ${r.cleared} 个`)
      this.load()
    },
    shortDir(d) {
      const parts = String(d).replace(/\\/g, '/').split('/').filter(Boolean)
      return parts[parts.length - 1] || d
    },
    display(c) { return DISPLAY[c] || c },
    termName(t) { return t.split(' × ').map(x => { const b = x.replace('²', ''); return (DISPLAY[b] || b) + (x.endsWith('²') ? '²' : '') }).join(' × ') },
    signed(v) { return v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(2)}%` },
    fmtRange(i) {
      const d = i.unit === 'L/h' ? 0 : i.unit === '℃' ? 1 : i.unit === 'MPa' ? 3 : 1
      return `${Number(i.range[0]).toFixed(d)} ~ ${Number(i.range[1]).toFixed(d)} ${i.unit}`
    },
    barWidth(o, i) {
      const mags = o.details.influence.filter(x => x.used).map(x => Math.max(Math.abs(x.effect), Math.abs(x.effect_low_flow || 0)))
      const max = Math.max(...mags, 1e-9)
      return `${Math.round(100 * Math.max(Math.abs(i.effect), Math.abs(i.effect_low_flow || 0)) / max)}%`
    },
    range(r, d) { return r ? `${Number(r[0]).toFixed(d)} ~ ${Number(r[1]).toFixed(d)}` : '—' },
    pct(v) { return v == null ? '—' : `${(v * 100).toFixed(2)}%` }
  }
}
</script>

<style lang="scss" scoped>
$ink: #0b1626;
$steel: #1e2b3c;
$mist: #6b7a90;
$paper: #f3f5f8;
$rule: #dfe5ec;
$accent: #0b6bcb;
$ok: #12805c;
$caution: #b26a00;

.md-page { padding: 20px 24px 28px; color: $steel; min-height: calc(100vh - 50px); background: $paper; }
.md-head {
  display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 16px;
  h2 { margin: 0; font-size: 22px; font-weight: 600; color: $ink; }
}
.head-actions { display: flex; gap: 8px; }
.job-bar {
  display: flex; align-items: center; gap: 10px; padding: 10px 14px; margin-bottom: 12px; font-size: 13px;
  background: #fff; border: 1px solid $rule; border-radius: 8px; color: $accent;
}
.job-track { flex: 1; height: 4px; background: $rule; border-radius: 2px; overflow: hidden; span { display: block; height: 100%; background: $accent; transition: width .3s; } }
.job-pct { min-width: 36px; text-align: right; font-variant-numeric: tabular-nums; }
.job-alert { margin-bottom: 12px; }

.md-body { display: grid; grid-template-columns: 280px minmax(0, 1fr); gap: 16px; align-items: start; }
.rail {
  position: sticky; top: 16px; display: flex; flex-direction: column; gap: 2px; background: $ink; border-radius: 10px; padding: 8px;
}
.rail-title { color: #8ea2bb; font-size: 12px; padding: 12px 12px 4px 16px; letter-spacing: 0.08em; }
.rail-item {
  position: relative; display: flex; flex-direction: column; gap: 3px; width: 100%; text-align: left; border: 0;
  background: transparent; color: #c7d2e0; padding: 12px 12px 12px 16px; border-radius: 6px; font: inherit;
  &.model {
    background: rgba(255, 255, 255, 0.06);
    &::before { content: ''; position: absolute; left: 4px; top: 12px; bottom: 12px; width: 3px; border-radius: 2px; background: var(--tone); }
  }
  &.ok { --tone: #{$ok}; }
  &.pending { --tone: #{$caution}; }
  &.nav {
    flex-direction: row; align-items: center; gap: 10px; padding: 10px 16px; cursor: pointer; font-size: 14px;
    i { color: #8ea2bb; }
    &:hover { background: rgba(255, 255, 255, 0.05); }
    &:focus-visible { outline: 2px solid #38bdf8; outline-offset: -2px; }
    &.active { background: #fff; color: $ink; i { color: $accent; } }
    .count { margin-left: auto; font-size: 12px; font-weight: normal; color: #8ea2bb; }
  }
}
.rail-name { font-size: 14px; font-weight: 600; color: #eef3fa; line-height: 1.4; }
.rail-method { font-size: 12px; color: #8ea2bb; }
.rail-meta {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 12px; color: #8ea2bb; margin-top: 2px;
  .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--tone); display: inline-block; }
  .sep { width: 1px; height: 10px; background: currentColor; opacity: 0.4; margin: 0 2px; }
}

.sheet { background: #fff; border: 1px solid $rule; border-radius: 10px; padding: 22px 24px 26px; min-width: 0; }
.block { scroll-margin-top: 16px; & + .block { margin-top: 26px; padding-top: 22px; border-top: 1px solid #edf0f4; } }
.sheet-head { margin-bottom: 16px; }
.title-block h3 { margin: 0; font-size: 18px; color: $ink; display: flex; align-items: center; gap: 8px; }
.facts {
  display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 1px; margin: 0;
  background: $rule; border: 1px solid $rule; border-radius: 8px; overflow: hidden;
  .fact { background: #fff; padding: 12px 16px; white-space: nowrap; &.wide { grid-column: span 2; } }
  dt { font-size: 12px; color: $mist; margin-bottom: 6px; }
  dd { margin: 0; font-size: 16px; color: $ink; font-weight: 600; line-height: 1.4; font-variant-numeric: tabular-nums;
    small { margin-left: 6px; color: $mist; font-size: 12px; font-weight: normal; } }
}
.sub { margin: 0 0 12px; font-size: 15px; color: $ink; font-weight: 600; }
.empty { color: $mist; font-size: 13px; padding: 8px 0; }
.muted { color: $mist; font-size: 12px; }
.hint { color: $mist; cursor: help; margin-left: 4px; }

.io { display: grid; grid-template-columns: minmax(0, 1.5fr) 40px minmax(0, 1fr); align-items: stretch; }
.io-col { border: 1px solid $rule; border-radius: 8px; padding: 14px 16px; background: #fbfcfd;
  &.out { background: #f4f9ff; border-color: #cfe2f6; } }
.io-title { font-size: 13px; color: $mist; margin-bottom: 10px; display: flex; align-items: center; gap: 6px;
  span { margin-left: auto; font-size: 12px; background: $paper; border-radius: 10px; padding: 0 8px; } }
.io-arrow { display: flex; align-items: center; justify-content: center; color: #9fb0c5; font-size: 20px; }
.io-group { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; & + .io-group { margin-top: 8px; } }
.io-group-name { width: 36px; font-size: 12px; color: $mist; }
.sig { display: inline-block; font-size: 13px; padding: 3px 10px; border-radius: 4px; background: #fff; border: 1px solid $rule; color: $steel;
  &.strong { border-color: #9cc5ee; color: $accent; } }
.out-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; font-size: 13px; padding: 6px 0;
  b { color: $ink; } .vs { color: $mist; font-size: 12px; }
  & + .out-row { border-top: 1px dashed #d5e3f2; } }

.dirs { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
.badge { font-size: 13px; padding: 4px 12px; border-radius: 14px; background: $paper; color: $steel; i { color: $accent; } }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 10px; }
.stat { border: 1px solid $rule; border-radius: 8px; padding: 12px 14px;
  b { display: block; font-size: 22px; color: $ink; font-variant-numeric: tabular-nums; }
  span { font-size: 12px; color: $mist; }
  &.main { background: #eef7f2; border-color: #bfe0cf; b { color: $ok; } } }
.collected { display: flex; align-items: center; justify-content: space-between; margin-top: 12px; padding: 10px 14px;
  border-radius: 8px; background: $paper; font-size: 13px;
  .col-text i:first-child { color: $accent; margin-right: 4px; } b { color: $ink; } }

.tbl { width: 100%; }
.note { margin: -4px 0 14px; font-size: 12px; color: $mist; line-height: 1.6; }
.detail { border: 1px solid $rule; border-radius: 8px; padding: 14px 16px; & + .detail { margin-top: 14px; } }
.detail-title { display: flex; align-items: baseline; gap: 10px; margin-bottom: 10px; b { color: $ink; font-size: 14px; } }
.detail-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }
.detail-sub { font-size: 12px; color: $mist; margin-bottom: 6px; }
.dtbl { width: 100%; border-collapse: collapse; font-size: 13px;
  th, td { padding: 7px 8px; border-bottom: 1px solid #edf0f4; text-align: left; vertical-align: top; }
  th { color: $mist; font-weight: normal; font-size: 12px; white-space: nowrap; }
  .num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .w { font-weight: 600; &.pos { color: $accent; } &.neg { color: $caution; } }
  .nowrap { white-space: nowrap; }
  tr.off td { color: #a9b4c2; }
  .flow-split { font-size: 11px; font-weight: normal; color: $mist; margin-top: 2px; }
  .bar-cell { width: 30%; vertical-align: middle; }
  .bar { display: block; height: 6px; border-radius: 3px; background: $accent; opacity: .55; min-width: 2px; } }

.chip { display: inline-block; font-size: 12px; padding: 1px 8px; margin: 2px 6px 2px 0; border-radius: 10px; background: $paper; }

.full { width: 100%; }
.dlg-label { font-size: 13px; color: $steel; margin-bottom: 8px; font-weight: 600; }
.dir-list { list-style: none; margin: 0 0 10px; padding: 0; border: 1px solid $rule; border-radius: 8px; max-height: 260px; overflow-y: auto;
  li { display: flex; align-items: center; gap: 10px; padding: 8px 12px; font-size: 13px;
    & + li { border-top: 1px solid #edf0f4; }
    > i { color: $accent; }
    &.bad { background: #fef4f4; > i { color: #d9534f; } } }
  .dir-main { flex: 1; min-width: 0; }
  .dir-path { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: $ink; }
  .dir-err { font-size: 12px; color: #c0392b; margin-top: 2px; }
  .dir-files { font-size: 12px; color: $mist; white-space: nowrap; }
  .dir-del { padding: 0; color: $mist; }
  .dir-empty { color: $mist; justify-content: center; } }
.dir-add { display: flex; gap: 8px; margin-bottom: 14px; }
.dlg-check { margin-top: 2px; }

@media (max-width: 1100px) {
  .md-body { grid-template-columns: minmax(0, 1fr); }
  .rail { position: static; }
  .io { grid-template-columns: minmax(0, 1fr); .io-arrow { transform: rotate(90deg); height: 32px; } }
  .facts { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
</style>
