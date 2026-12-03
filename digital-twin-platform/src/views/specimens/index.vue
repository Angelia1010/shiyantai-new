<template>
  <div class="sp-page">
    <header class="sp-head">
      <div>
        <h2>诊断模型</h2>
        <p class="lead">诊断方案决定诊断时用哪些模型。试验台模型全台共用（换被试件不用重建）；每个被试件自动学习自己的健康基准，
          学习完成后冻结，之后只和它自己比较。只用 9 个诊断信号。</p>
      </div>
      <div class="head-actions">
        <span class="current-label">在台被试件</span>
        <el-select v-model="currentId" size="small" clearable placeholder="未设置（按目录识别）" class="current-select"
                   @change="onCurrent">
          <el-option v-for="s in specimens" :key="s.id" :label="s.name" :value="s.id" />
        </el-select>
        <el-tooltip content="试验台实时数据、自动诊断时，数据目录无法识别被试件就按这里的设置" placement="bottom">
          <i class="el-icon-question hint" />
        </el-tooltip>
        <el-button size="small" type="primary" icon="el-icon-plus" @click="openEdit(null)">新建被试件</el-button>
      </div>
    </header>

    <div v-if="job.state === 'running'" class="job-bar">
      <i class="el-icon-loading" />
      正在把 {{ job.directory }} 导入“{{ job.specimen_name }}”：{{ job.done }}/{{ job.total }} {{ job.current }}
      <span class="job-track"><span :style="{ width: jobPercent + '%' }" /></span>
    </div>

    <div v-loading="loading" class="sp-body">
      <nav class="rail" aria-label="诊断方案、试验台模型与被试件">
        <button type="button" :class="['rail-item', 'ok', { active: selected === 'scheme' }]" @click="select('scheme')">
          <span class="rail-name">诊断方案</span>
          <span class="rail-method">诊断时用哪些模型、怎样参与结论</span>
          <span class="rail-meta"><i class="dot" />{{ schemeText }}</span>
        </button>
        <div class="rail-title">模型</div>
        <button type="button" :class="['rail-item', bench ? 'ok' : 'pending', { active: selected === 'bench' }]" @click="select('bench')">
          <span class="rail-name">试验台模型</span>
          <span class="rail-method">实际流量、油温、P1 → P5、P6、P9、流量计偏差</span>
          <span class="rail-meta">
            <i class="dot" />{{ bench ? `v${bench.version} · ${bench.summary.samples} 条样本` : '未建立' }}
            <template v-if="benchCandidate"><span class="sep" /><b class="flag">有待确认版本</b></template>
          </span>
        </button>
        <div class="rail-title">被试件</div>
        <button v-for="s in specimens" :key="s.id" type="button"
                :class="['rail-item', s.state === 'ready' ? 'ok' : 'pending', { active: selected === s.id }]" @click="select(s.id)">
          <span class="rail-name">{{ s.name }}<i v-if="s.id === currentId" class="el-icon-location-information on-bench" title="在台" /></span>
          <span class="rail-method">{{ [s.model_code, s.serial].filter(Boolean).join(' · ') || '（未填写型号）' }}</span>
          <span class="rail-meta">
            <i class="dot" />{{ s.state_text }}
            <span class="sep" />
            <template v-if="s.state === 'ready' && s.active">v{{ s.active.version }} · 误差 {{ pct(s.active.summary.flow.error) }}</template>
            <template v-else>合格样本 {{ s.trainable }}</template>
            <template v-if="s.candidate"><span class="sep" /><b class="flag">待确认</b></template>
          </span>
        </button>
        <div v-if="!loading && !specimens.length" class="rail-empty">还没有被试件。诊断时会按数据目录自动建档，也可以手动新建。</div>
      </nav>

      <!-- 诊断方案 -->
      <section v-if="selected === 'scheme'" class="sheet">
        <div class="sheet-head">
          <div class="title-block">
            <h3>诊断方案</h3>
            <p class="desc">保存的方案用于试验台实时监控与后台自动诊断；在“自动诊断”页处理文件时可以临时修改（只影响那一次）。
              每份报告都会列出实际用到的模型。</p>
          </div>
          <div class="sheet-actions">
            <el-button size="small" @click="resetScheme">恢复默认</el-button>
            <el-button size="small" type="primary" :disabled="!schemeDirty" :loading="busy" @click="onSaveScheme">保存方案</el-button>
          </div>
        </div>
        <scheme-editor v-if="schemeDraft" v-model="schemeDraft" :options="schemeOptions" @input="schemeDirty = true" />
      </section>

      <!-- 试验台模型 -->
      <section v-else-if="selected === 'bench'" class="sheet">
        <div class="sheet-head">
          <div class="title-block">
            <h3>试验台模型</h3>
            <p class="desc">按实际流量（两只诊断流量计扣除固有偏差后的均值）、油温、P1 给出 P5、P6、P9 与两只流量计的固有偏差，
              以及健康基准（噪声水平、密度、涡轮流量计偏差）。所有被试件的健康数据一起训练，与被试件无关。</p>
          </div>
          <div class="sheet-actions">
            <el-button size="small" icon="el-icon-cpu" :loading="busy" @click="onBuildBench">用全部健康样本重建</el-button>
          </div>
        </div>
        <div v-if="!bench" class="empty">还没有试验台模型。导入正常数据（合格健康样本达到 12 条）后自动建立。</div>
        <template v-else>
          <el-alert v-if="benchCandidate" type="warning" :closable="false" class="candidate">
            <div slot="title">候选版本 v{{ benchCandidate.version }}（{{ TRIGGER_TEXT[benchCandidate.trigger] || '' }}，{{ time(benchCandidate.created_at) }}）</div>
            <div class="cand-body">
              <p>样本 {{ benchCandidate.summary.samples }} 条，流量范围
                {{ range(benchCandidate.summary.ranges.flow, 0) }} L/h（当前 {{ range(bench.summary.ranges.flow, 0) }} L/h）。
                试验台模型是所有诊断的参照，确认后才替换。</p>
              <table v-if="benchCandidate.summary.comparison" class="mini">
                <thead><tr><th>输出</th><th>当前误差</th><th>候选误差</th><th>预测最大差别</th></tr></thead>
                <tbody>
                  <tr v-for="o in benchCandidate.summary.comparison.outputs" :key="o.column">
                    <td>{{ o.column }}</td>
                    <td>{{ fmtErr(o.error_old, o.relative) }}</td>
                    <td :class="{ better: o.error_new < o.error_old }">{{ fmtErr(o.error_new, o.relative) }}</td>
                    <td>{{ fmtErr(o.max_difference, o.relative) }}</td>
                  </tr>
                </tbody>
              </table>
              <div class="cand-actions">
                <el-button size="mini" type="primary" @click="onActivate(benchCandidate)">启用候选版本</el-button>
                <el-button size="mini" @click="onReject(benchCandidate)">放弃</el-button>
              </div>
            </div>
          </el-alert>

          <dl class="facts">
            <div class="fact"><dt>当前版本</dt><dd>v{{ bench.version }}（{{ time(bench.activated_at) }} 启用）</dd></div>
            <div class="fact"><dt>健康样本</dt><dd>{{ bench.summary.samples }} 条，来自 {{ bench.summary.specimens.length }} 个被试件</dd></div>
            <div class="fact"><dt>流量范围</dt><dd>{{ range(bench.summary.ranges.flow, 0) }} L/h</dd></div>
            <div class="fact"><dt>油温范围</dt><dd>{{ range(bench.summary.ranges.temperature, 1) }} ℃</dd></div>
          </dl>

          <h4 class="sub">压力输出</h4>
          <el-table :data="bench.summary.outputs" size="small" class="tbl">
            <el-table-column prop="column" label="测点" width="140" />
            <el-table-column prop="structure" label="结构（按交叉验证自动选择）" min-width="220" />
            <el-table-column label="正常离散" width="110">
              <template slot-scope="{ row }">{{ fmtErr(row.error, row.relative) }}</template>
            </el-table-column>
            <el-table-column label="各次安装偏差" min-width="200">
              <template slot-scope="{ row }">
                <span v-for="(v, sid) in row.offsets" :key="sid" class="chip">{{ nameOf(sid) }} {{ fmtSigned(v, row.relative) }}</span>
              </template>
            </el-table-column>
          </el-table>

          <h4 class="sub">流量计固有偏差
            <el-tooltip content="两只诊断流量计相对两者均值的偏差。“各次安装”之间变化明显（如超过 0.5%）说明在两次测试之间有一只表漂移了，可在诊断趋势中继续观察" placement="top"><i class="el-icon-question" /></el-tooltip>
          </h4>
          <el-table :data="bench.summary.meters" size="small" class="tbl">
            <el-table-column prop="column" label="流量计" width="140" />
            <el-table-column label="平均偏差" width="100"><template slot-scope="{ row }">{{ fmtSigned(row.bias_mean, true) }}</template></el-table-column>
            <el-table-column label="同次安装内离散" width="130"><template slot-scope="{ row }">{{ pct(row.error) }}</template></el-table-column>
            <el-table-column label="各次安装" min-width="220">
              <template slot-scope="{ row }">
                <span v-for="(v, sid) in row.offsets" :key="sid" :class="['chip', { warn: Math.abs(v) > 0.004 }]">{{ nameOf(sid) }} {{ fmtSigned(v, true) }}</span>
              </template>
            </el-table-column>
          </el-table>

          <template v-if="bench.summary.health && bench.summary.health.samples">
            <h4 class="sub">健康基准（随该版本一起建立）</h4>
            <dl class="facts">
              <div v-if="bench.summary.health.density" class="fact"><dt>燃油密度（20 ℃）</dt>
                <dd>{{ bench.summary.health.density.rho20.toFixed(1) }} kg/m³<br>
                  <small>每 ℃ {{ bench.summary.health.density.slope.toFixed(2) }} kg/m³</small></dd></div>
              <div v-for="t in bench.summary.health.turbine" :key="t.meter" class="fact">
                <dt>涡轮流量计模型 · {{ t.meter }}</dt>
                <dd>固有偏差 {{ fmtSigned(t.bias, true) }}<br><small>离散 {{ pct(t.std) }}（{{ t.n }} 条）</small></dd>
              </div>
            </dl>
            <div class="noise">
              <span class="label">短时波动（噪声检查的基准）：</span>
              <span v-for="sg in bench.summary.health.signals" :key="sg.column" class="chip">{{ sg.column }} {{ pct(sg.cv) }}</span>
            </div>
          </template>

          <h4 class="sub">版本</h4>
          <versions :rows="benchVersions" @activate="onActivate" />
        </template>
      </section>

      <!-- 被试件 -->
      <section v-else-if="detail" class="sheet">
        <div class="sheet-head">
          <div class="title-block">
            <h3>{{ detail.name }} <el-tag size="mini" :type="STATE_TAG[detail.state]">{{ detail.state_text }}</el-tag></h3>
            <p class="desc">{{ [detail.model_code && `型号 ${detail.model_code}`, detail.serial && `编号 ${detail.serial}`, detail.note].filter(Boolean).join(' · ') }}</p>
            <div class="badges">
              <span v-for="d in detail.directories" :key="d" class="badge"><i class="el-icon-folder" /> {{ d }}</span>
              <span class="badge mono">{{ detail.id }}</span>
            </div>
          </div>
          <div class="sheet-actions">
            <el-button size="small" icon="el-icon-edit" @click="openEdit(detail)">编辑</el-button>
            <el-button size="small" type="primary" icon="el-icon-upload2" :disabled="job.state === 'running'" @click="openImport">导入数据</el-button>
            <el-dropdown trigger="click" @command="onMore">
              <el-button size="small" icon="el-icon-more" aria-label="更多操作" />
              <el-dropdown-menu slot="dropdown">
                <el-dropdown-item command="build">用当前样本重建模型</el-dropdown-item>
                <el-dropdown-item command="reset" :disabled="detail.state !== 'ready'">维修后重新学习</el-dropdown-item>
                <el-dropdown-item command="delete" divided class="danger-item">删除被试件</el-dropdown-item>
              </el-dropdown-menu>
            </el-dropdown>
          </div>
        </div>

        <!-- 学习进度 -->
        <div v-if="detail.state === 'learning'" class="learning">
          <div class="learning-head">
            <b>学习中</b>：工况覆盖达标后自动建立该被试件的数据基准并启用。期间照常按试验台模型诊断流量计、压力测点、管路与泄漏；
            被试泵出力与温升在数据基准建立后判断（指定了仿真模型时，用标定后的仿真模型判断）。
          </div>
          <ul v-if="detail.coverage && detail.coverage.missing.length" class="missing">
            <li v-for="m in detail.coverage.missing" :key="m"><i class="el-icon-circle-close" /> 还缺：{{ m }}</li>
          </ul>
          <p v-else class="ready-note"><i class="el-icon-circle-check" /> 覆盖度已达标，下一次诊断后自动建立（或点“用当前样本重建模型”）。</p>
        </div>

        <el-alert v-if="detail.candidate" type="warning" :closable="false" class="candidate">
          <div slot="title">候选版本 v{{ detail.candidate.version }}：每转流量误差 {{ pct(detail.candidate.summary.flow.error) }}
            （当前 {{ detail.active ? pct(detail.active.summary.flow.error) : '—' }}），样本 {{ detail.candidate.summary.samples }} 条</div>
          <div class="cand-actions">
            <el-button size="mini" type="primary" @click="onActivate(detail.candidate)">启用候选版本</el-button>
            <el-button size="mini" @click="onReject(detail.candidate)">放弃</el-button>
          </div>
        </el-alert>

        <dl v-if="detail.active" class="facts">
          <div class="fact"><dt>健康基准</dt><dd>v{{ detail.active.version }}（{{ time(detail.active.activated_at) }} 启用，已冻结）</dd></div>
          <div class="fact"><dt>每转流量</dt><dd>{{ detail.active.summary.flow.structure }}<br><small>交叉验证误差 {{ pct(detail.active.summary.flow.error) }}</small></dd></div>
          <div class="fact"><dt>温升</dt>
            <dd v-if="detail.active.summary.rise">{{ detail.active.summary.rise.enabled ? '启用' : '不启用' }}<br><small>误差 {{ detail.active.summary.rise.error.toFixed(2) }} ℃</small></dd>
            <dd v-else>—</dd>
          </div>
          <div class="fact"><dt>建模范围</dt>
            <dd>{{ range(detail.active.summary.ranges.speed, 0) }} rpm<br><small>{{ range(detail.active.summary.ranges.temperature, 1) }} ℃</small></dd>
          </div>
        </dl>

        <el-row :gutter="16">
          <el-col :span="detail.active ? 14 : 24">
            <h4 class="sub">工况覆盖（合格健康样本数：转速 × 油温段）</h4>
            <table v-if="coverageGrid.rows.length" class="grid">
              <thead><tr><th>转速 \ 油温</th><th v-for="t in coverageGrid.temps" :key="t">{{ t }}–{{ t + coverageGrid.width }} ℃</th></tr></thead>
              <tbody>
                <tr v-for="r in coverageGrid.rows" :key="r.speed">
                  <th>{{ r.speed }}</th>
                  <td v-for="t in coverageGrid.temps" :key="t" :class="cellClass(r.cells[t])">{{ r.cells[t] || '' }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="empty">还没有合格的健康样本。</p>
          </el-col>
          <el-col v-if="detail.active" :span="10">
            <h4 class="sub">健康基准：转速 – 流量（{{ detail.curves.temperature }} ℃）</h4>
            <div ref="curve" class="curve" />
          </el-col>
        </el-row>

        <h4 class="sub">仿真模型（被试泵参照）
          <el-tooltip content="诊断方案中被试泵判断为“自动”时：该被试件还没有数据基准，就用这里指定的仿真模型（如 AMESim），按该被试件的健康样本标定后使用" placement="top"><i class="el-icon-question" /></el-tooltip>
        </h4>
        <div class="channels">
          <el-select v-model="simModel" size="mini" clearable placeholder="不指定" style="width: 280px" @change="saveSimModel">
            <el-option v-for="m in simModels" :key="m.id" :label="m.name + (m.available ? '' : '（还没有结果）')" :value="m.id" />
          </el-select>
          <span class="muted">学习完成前，新被试件也能判断被试泵出力</span>
        </div>

        <h4 class="sub">样本（{{ detail.sample_rows.length }} 条，可参与训练 {{ detail.trainable }} 条）</h4>
        <el-table :data="detail.sample_rows" size="small" class="tbl" max-height="420" :row-class-name="sampleRowClass">
          <el-table-column label="文件" min-width="200" show-overflow-tooltip>
            <template slot-scope="{ row }">{{ shortFile(row.file) }}</template>
          </el-table-column>
          <el-table-column label="转速" width="70"><template slot-scope="{ row }">{{ num(row.speed, 0) }}</template></el-table-column>
          <el-table-column label="油温" width="70"><template slot-scope="{ row }">{{ num(row.temperature, 1) }}</template></el-table-column>
          <el-table-column label="P1" width="64"><template slot-scope="{ row }">{{ num(row.p1, 3) }}</template></el-table-column>
          <el-table-column label="流量" width="74"><template slot-scope="{ row }">{{ num(row.flow, 1) }}</template></el-table-column>
          <el-table-column v-if="detail.active" label="相对基准" width="84">
            <template slot-scope="{ row }">{{ row.output_deviation == null ? '—' : fmtSigned(row.output_deviation, true) }}</template>
          </el-table-column>
          <el-table-column label="质量" width="70">
            <template slot-scope="{ row }">
              <el-tooltip v-if="!row.quality_ok" :content="row.reasons.join('；')" placement="top"><el-tag size="mini" type="info">不合格</el-tag></el-tooltip>
              <el-tag v-else size="mini" type="success">合格</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="判定" width="96">
            <template slot-scope="{ row }">
              <el-select :value="row.label || ''" size="mini" @change="v => onLabel(row, v)">
                <el-option :label="`自动（${HEALTH_TEXT[row.health] || '未知'}）`" value="" />
                <el-option label="正常" value="healthy" />
                <el-option label="故障" value="fault" />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column label="参与训练" width="80" align="center">
            <template slot-scope="{ row }">
              <el-switch :value="!row.excluded" :disabled="!row.quality_ok" @change="v => onExclude(row, !v)" />
            </template>
          </el-table-column>
          <el-table-column label="在模型中" width="72" align="center">
            <template slot-scope="{ row }"><i v-if="row.in_model" class="el-icon-check" /></template>
          </el-table-column>
        </el-table>

        <h4 class="sub">版本</h4>
        <versions :rows="detail.versions" @activate="onActivate" />
      </section>
    </div>

    <!-- 新建/编辑 -->
    <el-dialog :title="edit.id ? '编辑被试件' : '新建被试件'" :visible.sync="editVisible" width="520px">
      <el-form label-width="96px" size="small">
        <el-form-item label="名称" required><el-input v-model="edit.name" placeholder="如 CB-503-02" /></el-form-item>
        <el-form-item label="型号"><el-input v-model="edit.model_code" /></el-form-item>
        <el-form-item label="编号"><el-input v-model="edit.serial" /></el-form-item>
        <el-form-item label="数据目录">
          <el-select v-model="edit.directories" multiple filterable allow-create default-first-option placeholder="输入目录名后回车" class="full">
            <el-option v-for="d in edit.directories" :key="d" :label="d" :value="d" />
          </el-select>
          <div class="form-hint">这些目录（任意一级目录名）里的数据自动识别为该被试件</div>
        </el-form-item>
        <el-form-item label="备注"><el-input v-model="edit.note" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <span slot="footer">
        <el-button size="small" @click="editVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="busy" @click="saveEdit">保存</el-button>
      </span>
    </el-dialog>

    <!-- 导入 -->
    <el-dialog title="导入已有数据" :visible.sync="importVisible" width="520px">
      <el-form label-width="96px" size="small">
        <el-form-item label="数据目录"><el-input v-model="imp.path" placeholder="完整路径，如 D:\试验数据\被试件2" /></el-form-item>
        <el-form-item label="">
          <el-checkbox v-model="imp.trusted">这些都是正常数据（直接作为健康样本）</el-checkbox>
          <div class="form-hint">不勾选时逐个诊断，诊断正常的才作为健康样本。导入后自动检查是否可以建立模型。</div>
        </el-form-item>
      </el-form>
      <span slot="footer">
        <el-button size="small" @click="importVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="busy" @click="startImport">开始导入</el-button>
      </span>
    </el-dialog>
  </div>
</template>

<script>
import * as echarts from 'echarts'
import {
  getAdaptiveStatus, getSpecimen, createSpecimen, updateSpecimen, deleteSpecimen, importSpecimenData, buildSpecimenModel,
  resetSpecimen, buildBenchModel, activateModel, rejectModel, updateSample, setCurrentSpecimen,
  STATE_TAG, TRIGGER_TEXT
} from '@/api/adaptive'
import Versions from './Versions'
import SchemeEditor from '@/components/SchemeEditor'
import { getScheme, saveScheme } from '@/api/adaptive'

const HEALTH_TEXT = { healthy: '正常', suspect: '可疑', unknown: '未知' }

export default {
  name: 'Specimens',
  components: { Versions, SchemeEditor },
  data() {
    return {
      loading: false, busy: false, status: null, selected: 'bench', detail: null, currentId: null,
      job: { state: 'idle' }, timer: null, chart: null,
      editVisible: false, edit: {}, importVisible: false, imp: { path: '', trusted: true },
      simModel: '', scheme: null, schemeDraft: null, schemeDirty: false,
      STATE_TAG, TRIGGER_TEXT, HEALTH_TEXT
    }
  },
  computed: {
    specimens() { return (this.status && this.status.specimens) || [] },
    bench() { return this.status && this.status.bench },
    benchCandidate() { return this.status && this.status.bench_candidate },
    benchVersions() { return (this.status && this.status.bench_versions) || [] },
    simModels() { return (this.status && this.status.sim_models) || [] },
    schemeOptions() { return (this.scheme && this.scheme.options) || { bench: [], specimen: [] } },
    schemeText() {
      const sch = this.scheme && this.scheme.scheme
      if (!sch) return '—'
      const opts = this.schemeOptions
      const name = (group, v) => ((opts[group] || []).find(o => o.value === v) || {}).label || v
      return `试验台：${name('bench', sch.bench.model).replace(/（.*）$/, '')}；被试泵：${name('specimen', sch.specimen.model).replace(/（.*）$/, '')}`
    },
    jobPercent() { return this.job.total ? Math.round(100 * this.job.done / this.job.total) : 0 },
    coverageGrid() {
      const rows = (this.detail && this.detail.sample_rows) || []
      const width = (this.detail && this.detail.coverage && this.detail.coverage.temperature_bin) || 5
      const bin = (this.detail && this.detail.coverage && this.detail.coverage.speed_bin) || 250
      const temps = new Set()
      const bySpeed = {}
      rows.filter(r => r.trainable && !r.before_reset && r.speed && r.temperature != null).forEach(r => {
        const n = Math.round(r.speed / bin) * bin
        const t = Math.floor(r.temperature / width) * width
        temps.add(t)
        bySpeed[n] = bySpeed[n] || {}
        bySpeed[n][t] = (bySpeed[n][t] || 0) + 1
      })
      return {
        width, temps: [...temps].sort((a, b) => a - b),
        rows: Object.keys(bySpeed).map(Number).sort((a, b) => a - b).map(speed => ({ speed, cells: bySpeed[speed] }))
      }
    }
  },
  created() {
    if (this.$route.query.tab === 'scheme') this.selected = 'scheme'
    this.load()
    this.loadScheme()
  },
  beforeDestroy() {
    clearInterval(this.timer)
    if (this.chart) this.chart.dispose()
  },
  methods: {
    async load(keep = true) {
      this.loading = !this.status
      try {
        this.status = await getAdaptiveStatus()
        this.currentId = this.status.current_specimen
        this.job = this.status.job || { state: 'idle' }
        if (this.job.state === 'running') this.poll()
        if (keep && this.selected !== 'bench' && this.selected !== 'scheme') {
          if (this.specimens.some(s => s.id === this.selected)) await this.loadDetail(this.selected)
          else this.select('bench')
        }
      } finally {
        this.loading = false
      }
    },
    async select(id) {
      this.selected = id
      this.detail = null
      if (id !== 'bench' && id !== 'scheme') await this.loadDetail(id)
    },
    async loadScheme() {
      this.scheme = await getScheme()
      this.schemeDraft = JSON.parse(JSON.stringify(this.scheme.scheme))
      this.schemeDirty = false
    },
    resetScheme() {
      this.schemeDraft = JSON.parse(JSON.stringify(this.scheme.default))
      this.schemeDirty = true
    },
    async onSaveScheme() {
      this.busy = true
      try {
        this.scheme = await saveScheme(this.schemeDraft)
        this.schemeDraft = JSON.parse(JSON.stringify(this.scheme.scheme))
        this.schemeDirty = false
        this.$message.success('诊断方案已保存，之后的诊断（含试验台实时、自动诊断）按此方案进行')
      } finally {
        this.busy = false
      }
    },
    async loadDetail(id) {
      this.detail = await getSpecimen(id)
      this.simModel = this.detail.sim_model || ''
      this.$nextTick(this.drawCurve)
    },
    drawCurve() {
      const el = this.$refs.curve
      if (!el || !this.detail || !this.detail.curves) return
      if (this.chart) this.chart.dispose()
      this.chart = echarts.init(el)
      const colors = ['#0b6bcb', '#12805c', '#b26a00']
      const pts = this.detail.sample_rows.filter(r => r.trainable && r.speed && r.flow)
      this.chart.setOption({
        grid: { left: 48, right: 12, top: 28, bottom: 36 },
        tooltip: { trigger: 'item' },
        legend: { top: 0, textStyle: { fontSize: 11 } },
        xAxis: { type: 'value', name: 'rpm', nameLocation: 'middle', nameGap: 22, scale: true },
        yAxis: { type: 'value', name: 'L/h', scale: true },
        series: [
          ...this.detail.curves.lines.map((l, i) => ({
            name: `基准 P1=${l.p1}`, type: 'line', showSymbol: false, lineStyle: { width: 2, color: colors[i % 3] },
            data: l.points.map(p => [p.speed, p.flow])
          })),
          { name: '健康样本', type: 'scatter', symbolSize: 6, itemStyle: { color: '#6b7a90' },
            data: pts.map(r => [Math.round(r.speed), Math.round(r.flow * 10) / 10]) }
        ]
      })
    },
    poll() {
      clearInterval(this.timer)
      this.timer = setInterval(async() => {
        const s = await getAdaptiveStatus()
        this.job = s.job || { state: 'idle' }
        if (this.job.state !== 'running') {
          clearInterval(this.timer)
          if (this.job.state === 'done') {
            const r = this.job.result || {}
            this.$notify({ title: '导入完成', type: 'success', duration: 8000,
              message: `样本 ${r.samples} 条${r.skipped && r.skipped.length ? `，跳过 ${r.skipped.length} 个文件` : ''}。${(r.events || []).join('；')}` })
          } else if (this.job.state === 'failed') {
            this.$message.error(`导入失败：${this.job.error}`)
          }
          this.load()
        }
      }, 1500)
    },
    async onCurrent(id) {
      await setCurrentSpecimen(id)
      this.$message.success(id ? '已设置在台被试件' : '已清除在台被试件')
    },
    openEdit(sp) {
      this.edit = sp ? { id: sp.id, name: sp.name, model_code: sp.model_code, serial: sp.serial, note: sp.note,
        directories: [...(sp.directories || [])] } : { name: '', model_code: '', serial: '', note: '', directories: [] }
      this.editVisible = true
    },
    async saveEdit() {
      this.busy = true
      try {
        const data = { ...this.edit }
        delete data.id
        const sp = this.edit.id ? await updateSpecimen(this.edit.id, data) : await createSpecimen(data)
        this.editVisible = false
        await this.load(false)
        await this.select(sp.id)
      } finally {
        this.busy = false
      }
    },
    async saveSimModel() {
      await updateSpecimen(this.detail.id, { sim_model: this.simModel || null })
      this.$message.success(this.simModel ? '已指定被试泵参照的仿真模型' : '已取消指定')
    },
    openImport() {
      this.imp = { path: '', trusted: true }
      this.importVisible = true
    },
    async startImport() {
      if (!this.imp.path.trim()) return this.$message.warning('请填写数据目录')
      this.busy = true
      try {
        this.job = await importSpecimenData(this.detail.id, this.imp.path.trim(), this.imp.trusted)
        this.importVisible = false
        this.poll()
      } finally {
        this.busy = false
      }
    },
    async onMore(cmd) {
      const sp = this.detail
      if (cmd === 'build') {
        const r = await buildSpecimenModel(sp.id)
        const m = r.model
        this.$message[m.status === 'rejected' ? 'warning' : 'success'](
          m.status === 'rejected' ? `未通过验收：${r.notes.join('；')}` : `已建立 v${m.version}（${m.status === 'active' ? '已启用' : '待确认'}）`)
      } else if (cmd === 'reset') {
        await this.$confirm(`“${sp.name}”维修后性能会变，重新学习后用新的数据建立健康基准（原基准归档，可回滚）。继续？`, '重新学习', { type: 'warning' })
        await resetSpecimen(sp.id)
      } else if (cmd === 'delete') {
        await this.$confirm(`删除“${sp.name}”以及它的全部样本和模型版本？诊断记录不受影响。此操作不能撤销。`, '删除被试件', { type: 'warning', confirmButtonText: '删除' })
        await deleteSpecimen(sp.id)
        this.selected = 'bench'
      }
      await this.load()
    },
    async onBuildBench() {
      this.busy = true
      try {
        const r = await buildBenchModel()
        this.$message.success(`已建立试验台模型 v${r.model.version}（${r.model.status === 'active' ? '已启用' : '待确认'}）`)
        await this.load()
      } finally {
        this.busy = false
      }
    },
    async onActivate(m) {
      await this.$confirm(`启用 v${m.version}？之后的诊断使用该版本（原版本归档，可随时切回）。`, '启用模型版本', { type: 'warning' })
      await activateModel(m.id)
      this.$message.success(`已启用 v${m.version}`)
      await this.load()
    },
    async onReject(m) {
      await rejectModel(m.id)
      await this.load()
    },
    async onExclude(row, excluded) {
      await updateSample(row.id, { excluded })
      row.excluded = excluded
      this.loadDetail(this.detail.id)
    },
    async onLabel(row, label) {
      await updateSample(row.id, { label })
      row.label = label
      this.loadDetail(this.detail.id)
    },
    nameOf(id) {
      const s = this.specimens.find(x => x.id === id)
      return s ? s.name : id
    },
    sampleRowClass({ row }) { return row.trainable && !row.before_reset ? '' : 'muted' },
    cellClass(n) { return !n ? 'c0' : n < 2 ? 'c1' : n < 4 ? 'c2' : 'c3' },
    shortFile(f) { return (f || '').split(/[\\/]/).slice(-2).join('/') },
    pct(v) { return v == null ? '—' : `${(v * 100).toFixed(2)}%` },
    fmtErr(v, rel) { return v == null ? '—' : rel ? `${(v * 100).toFixed(2)}%` : `${(v * 1000).toFixed(1)} kPa` },
    fmtSigned(v, rel) {
      if (v == null) return '—'
      const s = v >= 0 ? '+' : ''
      return rel ? `${s}${(v * 100).toFixed(2)}%` : `${s}${(v * 1000).toFixed(1)} kPa`
    },
    num(v, d) { return v == null ? '—' : Number(v).toFixed(d) },
    range(r, d) { return r ? `${Number(r[0]).toFixed(d)}–${Number(r[1]).toFixed(d)}` : '—' },
    time(ms) { return ms ? new Date(ms).toLocaleString('zh-CN', { hour12: false }) : '—' }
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

.sp-page { padding: 20px 24px 28px; color: $steel; min-height: calc(100vh - 50px); background: $paper; }
.sp-head {
  display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 16px;
  h2 { margin: 0; font-size: 22px; font-weight: 600; color: $ink; }
  .lead { margin: 6px 0 0; color: $mist; font-size: 13px; max-width: 640px; }
}
.head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.current-label { font-size: 13px; color: $mist; }
.current-select { width: 200px; }
.hint { color: $mist; cursor: help; }
.job-bar {
  display: flex; align-items: center; gap: 8px; padding: 10px 14px; margin-bottom: 12px; font-size: 13px;
  background: #fff; border: 1px solid $rule; border-radius: 8px;
}
.job-track { flex: 1; height: 4px; background: $rule; border-radius: 2px; overflow: hidden; span { display: block; height: 100%; background: $accent; } }

.sp-body { display: grid; grid-template-columns: 300px minmax(0, 1fr); gap: 16px; align-items: start; min-height: 420px; }
.rail {
  position: sticky; top: 16px; display: flex; flex-direction: column; background: $ink; border-radius: 10px; padding: 8px;
  max-height: calc(100vh - 140px); overflow-y: auto;
}
.rail-title { color: #8ea2bb; font-size: 12px; padding: 12px 12px 4px 16px; letter-spacing: 0.08em; }
.rail-item {
  position: relative; display: flex; flex-direction: column; gap: 3px; width: 100%; text-align: left; border: 0;
  background: transparent; color: #c7d2e0; padding: 12px 12px 12px 16px; border-radius: 6px; cursor: pointer; font: inherit;
  &::before { content: ''; position: absolute; left: 4px; top: 12px; bottom: 12px; width: 3px; border-radius: 2px; background: var(--tone); }
  &:hover { background: rgba(255, 255, 255, 0.05); }
  &:focus-visible { outline: 2px solid #38bdf8; outline-offset: -2px; }
  &.active { background: #fff; color: $steel; .rail-name { color: $ink; } .rail-method, .rail-meta { color: $mist; } }
  &.ok { --tone: #{$ok}; }
  &.pending { --tone: repeating-linear-gradient(180deg, #{$caution} 0 4px, transparent 4px 7px); }
}
.rail-name { font-size: 14px; font-weight: 600; color: #eef3fa; line-height: 1.4; }
.on-bench { margin-left: 6px; color: #38bdf8; }
.rail-method { font-size: 12px; color: #8ea2bb; }
.rail-meta {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 12px; color: #8ea2bb;
  .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--tone); display: inline-block; }
  .sep { width: 1px; height: 10px; background: currentColor; opacity: 0.4; }
  .flag { color: $caution; font-weight: 600; }
}
.rail-empty { color: #8ea2bb; font-size: 13px; padding: 16px; line-height: 1.6; }

.sheet { background: #fff; border: 1px solid $rule; border-radius: 10px; padding: 20px 22px 24px; min-width: 0; }
.sheet-head { display: flex; justify-content: space-between; gap: 16px; margin-bottom: 14px; }
.title-block h3 { margin: 0; font-size: 18px; color: $ink; display: flex; align-items: center; gap: 8px; }
.desc { margin: 6px 0 0; color: $mist; font-size: 13px; line-height: 1.6; }
.badges { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.badge { font-size: 12px; padding: 2px 8px; border-radius: 10px; background: $paper; color: $steel; &.mono { font-family: Menlo, Consolas, monospace; color: $mist; } }
.sheet-actions { display: flex; gap: 8px; align-items: flex-start; flex-shrink: 0; }
.facts {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 1px; margin: 0 0 18px;
  background: $rule; border: 1px solid $rule; border-radius: 8px; overflow: hidden;
  .fact { background: #fff; padding: 10px 14px; }
  dt { font-size: 12px; color: $mist; margin-bottom: 4px; }
  dd { margin: 0; font-size: 14px; color: $ink; line-height: 1.5; small { color: $mist; font-size: 12px; } }
}
.sub { margin: 20px 0 8px; font-size: 14px; color: $ink; font-weight: 600; i { color: $mist; font-weight: normal; cursor: help; } }
.tbl { width: 100%; }
.chip { display: inline-block; font-size: 12px; padding: 1px 8px; margin: 2px 4px 2px 0; border-radius: 10px; background: $paper;
  &.warn { background: #fdf3e2; color: $caution; } }
.empty { color: $mist; font-size: 13px; padding: 8px 0; }
.candidate { margin-bottom: 16px; }
.cand-body p { margin: 4px 0 8px; }
.cand-actions { margin-top: 8px; }
.mini { border-collapse: collapse; font-size: 12px; margin: 4px 0;
  th, td { border: 1px solid #ecd9b5; padding: 3px 10px; text-align: left; }
  td.better { color: $ok; font-weight: 600; } }
.learning { background: #fdf8ef; border: 1px solid #f0dfbd; border-radius: 8px; padding: 12px 14px; margin-bottom: 16px; font-size: 13px; line-height: 1.6; }
.missing { margin: 8px 0 0; padding: 0; list-style: none; li { color: $caution; } }
.ready-note { margin: 8px 0 0; color: $ok; }
.grid { border-collapse: collapse; font-size: 12px;
  th, td { border: 1px solid $rule; padding: 4px 10px; text-align: center; min-width: 56px; }
  thead th { background: $paper; color: $mist; font-weight: normal; }
  tbody th { background: $paper; color: $steel; }
  .c0 { background: #fff; } .c1 { background: #e3f0fb; } .c2 { background: #b9d8f3; } .c3 { background: #7fb6e6; color: #fff; } }
.curve { height: 240px; }
.channels { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; font-size: 13px; }
.muted { color: $mist; font-size: 12px; }
.noise { font-size: 13px; line-height: 2; .label { color: $mist; } }
.full { width: 100%; }
.form-hint { font-size: 12px; color: $mist; line-height: 1.5; margin-top: 4px; }
::v-deep .muted td { color: #aab4c2; }
.danger-item { color: #c0392b; }
</style>
