<template>
  <div v-loading="loading" class="m5-page">
    <header class="m5-head">
      <div>
        <h2>{{ info.name || '诊断模型' }}</h2>
        <div v-if="meta" class="sub">
          当前启用 v{{ meta.version }}<template v-if="meta.builtin">（出厂版本）</template> · {{ meta.created }} · 合格样本 {{ meta.samples }} 个
        </div>
        <div v-else class="sub">还没有可用的模型，请先训练</div>
      </div>
      <div class="head-actions">
        <el-button size="small" icon="el-icon-refresh" @click="load">刷新</el-button>
        <el-button size="small" type="primary" icon="el-icon-cpu" :disabled="running" @click="openTrain">训练模型</el-button>
      </div>
    </header>

    <div v-if="job && job.state === 'running'" class="job-bar">
      <i class="el-icon-loading" /> 正在训练：{{ job.message }}
      <span class="job-track"><span :style="{ width: jobPercent + '%' }" /></span>
    </div>
    <el-alert v-else-if="job && job.state === 'failed'" type="error" :closable="false" show-icon :title="`训练失败：${job.message}`" class="gap" />

    <el-row :gutter="16">
      <el-col :span="14">
        <el-card shadow="never" class="gap">
          <div slot="header" class="card-title">输出</div>
          <el-empty v-if="!info.outputs || !info.outputs.length" description="暂无" :image-size="60" />
          <div v-for="o in info.outputs" :key="o.column" class="output">
            <div class="o-head">
              <b>{{ o.label }}</b>
              <span class="muted">采集值：{{ o.column }}</span>
              <span class="err">预测误差 {{ pct(o.cv_error) }}</span>
            </div>
            <div class="formula">{{ o.structure }}</div>
            <div class="o-meta">
              <span>使用的输入：{{ o.inputs_used.join('、') }}</span>
              <span>正常离散 {{ pct(o.noise) }}</span>
              <span>拟合残差 {{ pct(o.fit_rms) }}</span>
            </div>
            <el-collapse class="cands">
              <el-collapse-item :title="`候选结构（${(o.candidates || []).length}）`">
                <table class="tbl">
                  <tr><th>结构</th><th class="num">交叉验证误差</th></tr>
                  <tr v-for="(c, i) in o.candidates" :key="i" :class="{ chosen: c.structure === chosenText(o) }">
                    <td>{{ c.structure }}</td><td class="num">{{ pct(c.cv) }}</td>
                  </tr>
                </table>
              </el-collapse-item>
              <el-collapse-item v-if="o.outliers && o.outliers.length" :title="`拟合时剔除的离群样本（${o.outliers.length}）`">
                <div v-for="f in o.outliers" :key="f" class="mono">{{ f }}</div>
              </el-collapse-item>
            </el-collapse>
          </div>
        </el-card>
      </el-col>
      <el-col :span="10">
        <el-card shadow="never" class="gap">
          <div slot="header" class="card-title">输入</div>
          <table class="tbl">
            <tr><th>信号</th><th>模型中的变量</th></tr>
            <tr v-for="i in info.inputs || []" :key="i.column"><td>{{ i.column }}</td><td>{{ i.label }}</td></tr>
          </table>
        </el-card>
        <el-card shadow="never" class="gap">
          <div slot="header" class="card-head">
            <span class="card-title">诊断正常的数据</span>
            <el-button v-if="collected.count" type="text" size="small" @click="clear">清空</el-button>
          </div>
          <div class="collected">
            <b>{{ collected.count || 0 }}</b> 个
            <span v-if="collected.temperature_range" class="muted">
              · 供油温度 {{ num(collected.temperature_range[0], 1) }} ~ {{ num(collected.temperature_range[1], 1) }} ℃
            </span>
          </div>
          <div class="muted">
            诊断结论为正常、两只流量计与预测值偏差都在 1% 以内的数据会自动收集（相同数据只计一次），重新训练时可以选择加入。
            <template v-if="collected.last">最近一次：{{ collected.last }}</template>
          </div>
        </el-card>
        <el-card v-if="meta" shadow="never" class="gap">
          <div slot="header" class="card-title">训练数据</div>
          <dl class="facts">
            <dt>数据目录</dt><dd><div v-for="d in meta.data_dirs || []" :key="d" class="mono">{{ d }}</div></dd>
            <template v-if="meta.data_stats">
              <dt>读取文件</dt><dd>{{ meta.data_stats.files }} 个</dd>
              <dt>重复数据</dt><dd>{{ meta.data_stats.duplicates }} 个（内容相同，只计一次）</dd>
              <template v-if="meta.data_stats.collected != null">
                <dt>诊断正常的数据</dt><dd>{{ meta.data_stats.collected }} 个</dd>
              </template>
              <dt>无法读取</dt><dd>{{ meta.data_stats.unreadable }} 个</dd>
              <dt>不合格</dt><dd>{{ meta.data_stats.rejected }} 个</dd>
            </template>
            <dt>合格样本</dt><dd>{{ meta.samples }} 个</dd>
            <template v-if="meta.temperature_range">
              <dt>供油温度范围</dt><dd>{{ num(meta.temperature_range[0], 1) }} ~ {{ num(meta.temperature_range[1], 1) }} ℃</dd>
            </template>
            <template v-if="meta.flow_range">
              <dt>流量范围</dt><dd>{{ num(meta.flow_range[0], 0) }} ~ {{ num(meta.flow_range[1], 0) }}</dd>
            </template>
            <dt v-if="meta.density_derived">油液密度</dt><dd v-if="meta.density_derived">按回油质量流量与齿轮流量计算</dd>
          </dl>
          <el-collapse v-if="(meta.rejected || []).length">
            <el-collapse-item :title="`不合格文件（${meta.rejected.length}）`">
              <div v-for="r in meta.rejected" :key="r.file" class="rej"><span class="mono">{{ r.file }}</span><span class="muted">{{ r.reason }}</span></div>
            </el-collapse-item>
          </el-collapse>
        </el-card>
      </el-col>
    </el-row>

    <el-card shadow="never" class="gap">
      <div slot="header" class="card-title">版本</div>
      <el-table :data="versions" size="small">
        <el-table-column label="版本" width="110">
          <template slot-scope="{ row }">v{{ row.version }}<el-tag v-if="row.builtin" size="mini" type="info" class="tag">出厂</el-tag></template>
        </el-table-column>
        <el-table-column prop="created" label="训练时间" width="170" />
        <el-table-column prop="samples" label="样本" width="80" />
        <el-table-column label="预测误差" min-width="220">
          <template slot-scope="{ row }">
            <span v-for="(v, k) in row.errors" :key="k" class="errs">{{ k }} {{ pct(v) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="与旧版本对比" min-width="230">
          <template slot-scope="{ row }">
            <template v-if="row.comparison">
              <div v-for="c in row.comparison.rows" :key="c.column" :class="['cmp', { worse: !c.ok }]">
                {{ c.column }} {{ pct(c.new) }}（v{{ row.comparison.against }} {{ pct(c.old) }}）
              </div>
            </template>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="训练数据" min-width="220" show-overflow-tooltip>
          <template slot-scope="{ row }">{{ (row.data_dirs || []).join('、') }}</template>
        </el-table-column>
        <el-table-column label="" width="110" align="right">
          <template slot-scope="{ row }">
            <el-tag v-if="row.active" size="small" type="success">启用中</el-tag>
            <el-button v-else type="text" size="small" @click="activate(row)">启用</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog title="训练模型" :visible.sync="trainVisible" width="560px">
      <el-form label-width="90px" size="small">
        <el-form-item label="数据目录">
          <el-select v-model="trainDirs" multiple filterable allow-create default-first-option style="width: 100%"
                     placeholder="输入数据目录后回车">
            <el-option v-for="d in dirOptions" :key="d" :label="d" :value="d" />
          </el-select>
          <div class="muted">相对数据根目录的路径或绝对路径；内容相同的数据文件只计一次</div>
        </el-form-item>
        <el-form-item label="">
          <el-checkbox v-model="trainCollected" :disabled="!collected.count">加入诊断正常的数据（{{ collected.count || 0 }} 个）</el-checkbox>
          <div class="muted">训练完成后与当前启用的版本在同一批数据上比较误差，不比它差才自动启用，否则只保存，可在版本列表中手动启用</div>
        </el-form-item>
      </el-form>
      <span slot="footer">
        <el-button size="small" @click="trainVisible = false">取消</el-button>
        <el-button size="small" type="primary" :disabled="!trainDirs.length && !trainCollected" :loading="starting" @click="train">开始训练</el-button>
      </span>
    </el-dialog>
  </div>
</template>

<script>
import { getModel503, trainModel503, activateModel503, clearCollected } from '@/api/model503'

export default {
  name: 'Model503',
  data() {
    return {
      loading: false, info: {}, versions: [], job: null, defaultDirs: [],
      trainVisible: false, trainDirs: [], trainCollected: false, starting: false, timer: null, collected: {}
    }
  },
  computed: {
    meta() { return this.info.model || null },
    running() { return !!(this.job && this.job.state === 'running') },
    jobPercent() {
      const j = this.job || {}
      return j.total ? Math.round(100 * j.done / j.total) : 0
    },
    dirOptions() {
      return Array.from(new Set([...this.defaultDirs, ...((this.meta && this.meta.data_dirs) || [])]))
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
          this.$notify({ title: '训练完成', message: this.job.message, type: this.job.activated ? 'success' : 'warning', duration: 0 })
        }
      } finally {
        this.loading = false
      }
      if (this.running) this.timer = setTimeout(this.load, 1500)
    },
    openTrain() {
      this.trainDirs = this.defaultDirs.slice()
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
      await this.$confirm(`启用 v${row.version}？之后诊断方案选择“当前启用的版本”时使用它。`, '启用版本', { type: 'warning' })
      await activateModel503(row.version)
      this.$message.success(`已启用 v${row.version}`)
      this.load()
    },
    async clear() {
      await this.$confirm(`清空自动收集的 ${this.collected.count} 个诊断正常的数据？已训练的版本不受影响。`, '清空', { type: 'warning' })
      const r = await clearCollected()
      this.$message.success(`已清空 ${r.cleared} 个`)
      this.load()
    },
    chosenText(o) {
      return o.structure.split(' = 常数 + ')[1] || ''
    },
    pct(v) { return v == null ? '—' : `${(v * 100).toFixed(2)}%` },
    num(v, d) { return v == null ? '—' : Number(v).toFixed(d) }
  }
}
</script>

<style lang="scss" scoped>
.m5-page { padding: 20px; }
.m5-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 12px;
  h2 { margin: 0 0 4px; font-size: 20px; }
  .sub { color: #6b7a90; font-size: 13px; } }
.gap { margin-bottom: 16px; }
.card-title { font-weight: 600; }
.card-head { display: flex; justify-content: space-between; align-items: center; }
.collected { margin-bottom: 6px; b { font-size: 20px; } }
.cmp { font-size: 12px; color: #12805c; &.worse { color: #b26a00; } }
.job-bar { display: flex; align-items: center; gap: 8px; padding: 8px 12px; margin-bottom: 12px; background: #ecf5ff; border-radius: 6px; font-size: 13px; color: #1f5fbf;
  .job-track { flex: 1; height: 4px; background: #d6e6fb; border-radius: 2px; span { display: block; height: 100%; background: #409eff; border-radius: 2px; } } }
.output + .output { margin-top: 16px; padding-top: 16px; border-top: 1px solid #ebeef5; }
.o-head { display: flex; align-items: baseline; gap: 12px; b { font-size: 15px; } .err { margin-left: auto; color: #12805c; font-weight: 600; } }
.formula { margin: 8px 0; padding: 8px 10px; background: #f6f8fa; border-radius: 4px; font-family: Consolas, Menlo, monospace; font-size: 13px; }
.o-meta { display: flex; flex-wrap: wrap; gap: 4px 18px; color: #6b7a90; font-size: 12px; }
.cands { margin-top: 6px; }
.tbl { width: 100%; border-collapse: collapse; font-size: 13px;
  th, td { padding: 6px 8px; border-bottom: 1px solid #ebeef5; text-align: left; }
  th { color: #6b7a90; font-weight: normal; }
  .num { text-align: right; white-space: nowrap; }
  tr.chosen td { color: #12805c; font-weight: 600; } }
.facts { display: grid; grid-template-columns: 96px 1fr; gap: 6px 12px; margin: 0 0 8px; font-size: 13px;
  dt { color: #6b7a90; } dd { margin: 0; } }
.mono { font-family: Consolas, Menlo, monospace; font-size: 12px; word-break: break-all; }
.muted { color: #8a96a6; font-size: 12px; }
.rej { display: flex; justify-content: space-between; gap: 12px; padding: 2px 0; }
.errs + .errs { margin-left: 14px; }
.tag { margin-left: 6px; }
</style>
