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
          <span class="rail-name">{{ info.name || '503 标准试验台诊断模型' }}</span>
          <span class="rail-method">诊断供油流量1-2、回油流量1-2</span>
          <span class="rail-meta">
            <i class="dot" />
            <template v-if="meta">运行中 · v{{ meta.version }}<span class="sep" />{{ meta.samples }} 个样本</template>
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
              <h3>{{ info.name || '503 标准试验台诊断模型' }}
                <el-tag v-if="meta" size="mini" type="success" effect="plain">运行中</el-tag>
                <el-tag v-else size="mini" type="info" effect="plain">未训练</el-tag>
              </h3>
              <p class="desc">按《503 标准试验台诊断输入与输出》建立：由试验台各信号预测供油、回油流量，与流量计采集值比较判断是否偏差。</p>
            </div>
          </div>
          <dl v-if="meta" class="facts">
            <div class="fact"><dt>当前版本</dt><dd>v{{ meta.version }}<small v-if="meta.builtin">出厂版本</small></dd></div>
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

        <!-- 训练数据 -->
        <div ref="data" class="block">
          <h4 class="sub">训练数据</h4>
          <template v-if="meta">
            <div class="dirs">
              <span v-for="d in meta.data_dirs || []" :key="d" class="badge" :title="d"><i class="el-icon-folder" /> {{ shortDir(d) }}</span>
            </div>
            <div v-if="meta.data_stats" class="stats">
              <div class="stat"><b>{{ meta.data_stats.files }}</b><span>数据文件</span></div>
              <div class="stat"><b>{{ meta.data_stats.duplicates }}</b><span>重复数据（只计一次）</span></div>
              <div v-if="meta.data_stats.collected != null" class="stat"><b>{{ meta.data_stats.collected }}</b><span>诊断正常的数据</span></div>
              <div class="stat"><b>{{ (meta.data_stats.rejected || 0) + (meta.data_stats.unreadable || 0) }}</b><span>不合格</span></div>
              <div class="stat main"><b>{{ meta.samples }}</b><span>参与训练</span></div>
            </div>
          </template>
          <div class="collected">
            <div class="col-text">
              <i class="el-icon-collection" />
              已自动收集诊断正常的数据 <b>{{ collected.count || 0 }}</b> 个
              <span v-if="collected.last" class="muted">· 最近 {{ collected.last }}</span>
              <el-tooltip content="诊断结论为正常、两只流量计与预测值接近的数据会自动收集，重新训练时可以选择加入" placement="top">
                <i class="el-icon-question hint" />
              </el-tooltip>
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
              <template slot-scope="{ row }">{{ row.created }}<span v-if="row.builtin" class="muted">（出厂）</span></template>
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

    <el-dialog title="训练模型" :visible.sync="trainVisible" width="560px">
      <el-form label-position="top" size="small">
        <el-form-item label="训练数据目录">
          <el-select v-model="trainDirs" multiple filterable allow-create default-first-option class="full"
                     placeholder="输入数据目录后回车">
            <el-option v-for="d in dirOptions" :key="d" :label="d" :value="d" />
          </el-select>
          <div class="form-hint">数据根目录下的文件夹名，或完整路径。请只选择设备正常时的数据；内容相同的文件只计一次。</div>
        </el-form-item>
        <el-form-item>
          <el-checkbox v-model="trainCollected" :disabled="!collected.count">加入自动收集的诊断正常数据（{{ collected.count || 0 }} 个）</el-checkbox>
        </el-form-item>
      </el-form>
      <div class="form-note"><i class="el-icon-info" /> 训练完成后与当前版本比较预测精度，精度不低于当前版本时自动启用，否则保留为未启用版本。</div>
      <span slot="footer">
        <el-button size="small" @click="trainVisible = false">取消</el-button>
        <el-button size="small" type="primary" :disabled="!trainDirs.length && !trainCollected" :loading="starting" @click="train">开始训练</el-button>
      </span>
    </el-dialog>
  </div>
</template>

<script>
import { getModel503, trainModel503, activateModel503, clearCollected } from '@/api/model503'

const SECTIONS = [
  { id: 'overview', label: '模型概况', icon: 'el-icon-data-board' },
  { id: 'signals', label: '使用的信号', icon: 'el-icon-connection' },
  { id: 'data', label: '训练数据', icon: 'el-icon-folder-opened' },
  { id: 'versions', label: '版本记录', icon: 'el-icon-time' }
]
// 按《503 标准试验台诊断输入与输出》的名称显示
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
      trainVisible: false, trainDirs: [], trainCollected: false, starting: false, timer: null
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
      this.trainDirs = this.dirOptions.slice()
      this.trainCollected = !!this.collected.count
      this.trainVisible = true
    },
    async train() {
      this.starting = true
      try {
        this.job = await trainModel503(this.trainDirs, this.trainCollected)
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
.desc { margin: 6px 0 0; color: $mist; font-size: 13px; line-height: 1.6; }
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
.chip { display: inline-block; font-size: 12px; padding: 1px 8px; margin: 2px 6px 2px 0; border-radius: 10px; background: $paper; }

.full { width: 100%; }
.form-hint { font-size: 12px; color: $mist; line-height: 1.5; margin-top: 4px; }
.form-note { font-size: 12px; color: $mist; background: $paper; border-radius: 6px; padding: 8px 12px; line-height: 1.6; i { color: $accent; } }

@media (max-width: 1100px) {
  .md-body { grid-template-columns: minmax(0, 1fr); }
  .rail { position: static; }
  .io { grid-template-columns: minmax(0, 1fr); .io-arrow { transform: rotate(90deg); height: 32px; } }
  .facts { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
</style>
