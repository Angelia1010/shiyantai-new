<template>
  <div class="scheme-editor">
    <table class="scheme">
      <thead>
        <tr>
          <th class="g">判断项</th>
          <th>使用的模型</th>
          <th class="m">方式</th>
          <th class="k">
            预警 / 异常倍数
            <el-tooltip content="阈值 = max(工程阈值, 倍数 × 正常离散)，倍数越大越不容易报" placement="top"><i class="el-icon-question" /></el-tooltip>
          </th>
          <th>对比（仅作参考）</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td class="g"><b>标准实验台数据拟合模型</b><div class="hint">流量计、压力测点、管路、泄漏</div></td>
          <td>
            <el-select v-model="local.bench.model" size="mini" class="wide" :disabled="disabled" @change="emit">
              <el-option v-for="o in options.bench" :key="o.value" :label="optLabel(o)" :value="o.value" />
            </el-select>
          </td>
          <td class="m">
            <el-select v-model="local.bench.mode" size="mini" :disabled="disabled" @change="emit">
              <el-option v-for="(label, value) in MODE_LABELS" :key="value" :label="label" :value="value" />
            </el-select>
          </td>
          <td class="k">
            <el-input-number v-model="local.bench.sigma_warn" size="mini" :min="1" :max="20" :step="0.5" controls-position="right"
                             :disabled="disabled" @change="emit" />
            <span>/</span>
            <el-input-number v-model="local.bench.sigma_alarm" size="mini" :min="1" :max="20" :step="0.5" controls-position="right"
                             :disabled="disabled" @change="emit" />
          </td>
          <td>
            <el-select v-model="local.bench.compare" size="mini" multiple collapse-tags placeholder="不对比" class="wide"
                       :disabled="disabled" @change="emit">
              <el-option v-for="o in compareOptions('bench')" :key="o.value" :label="optLabel(o)" :value="o.value" />
            </el-select>
          </td>
        </tr>
        <tr :class="{ inactive: single }">
          <td class="g"><b>被试泵判断</b><div class="hint">被试泵出力、温升</div></td>
          <td>
            <el-select v-model="local.specimen.model" size="mini" class="wide" :disabled="disabled || single" @change="emit">
              <el-option v-for="o in options.specimen" :key="o.value" :label="optLabel(o)" :value="o.value" />
            </el-select>
            <div v-if="single" class="hint">由所选单一模型判断</div>
          </td>
          <td class="m">
            <el-select v-model="local.specimen.mode" size="mini" :disabled="disabled || single" @change="emit">
              <el-option v-for="(label, value) in MODE_LABELS" :key="value" :label="label" :value="value" />
            </el-select>
          </td>
          <td class="k">
            <el-input-number v-model="local.specimen.sigma_warn" size="mini" :min="1" :max="20" :step="0.5" controls-position="right"
                             :disabled="disabled || single" @change="emit" />
            <span>/</span>
            <el-input-number v-model="local.specimen.sigma_alarm" size="mini" :min="1" :max="20" :step="0.5" controls-position="right"
                             :disabled="disabled || single" @change="emit" />
          </td>
          <td>
            <el-select v-model="local.specimen.compare" size="mini" multiple collapse-tags placeholder="不对比" class="wide"
                       :disabled="disabled || single" @change="emit">
              <el-option v-for="o in compareOptions('specimen')" :key="o.value" :label="optLabel(o)" :value="o.value" />
            </el-select>
          </td>
        </tr>
        <tr>
          <td class="g"><b>辅助检查</b><div class="hint">一级结论怀疑流量计时才做</div></td>
          <td>
            <el-select v-model="local.auxiliary.turbine_model" size="mini" class="wide" :disabled="disabled" @change="emit">
              <el-option v-for="o in options.auxiliary || []" :key="o.value" :label="optLabel(o)" :value="o.value" />
            </el-select>
          </td>
          <td class="m">
            <el-select v-model="local.auxiliary.turbine" size="mini" :disabled="disabled" @change="emit">
              <el-option v-for="(label, value) in MODE_LABELS" :key="value" :label="label" :value="value" />
            </el-select>
          </td>
          <td class="k" />
          <td />
        </tr>
      </tbody>
    </table>
  </div>
</template>

<script>
import { MODE_LABELS } from '@/api/adaptive'

function clone(v) {
  return JSON.parse(JSON.stringify(v || {}))
}

const EMPTY = {
  bench: { model: 'auto', mode: 'decisive', sigma_warn: 4, sigma_alarm: 7, compare: [] },
  specimen: { model: 'auto', mode: 'decisive', sigma_warn: 4, sigma_alarm: 7, compare: [] },
  auxiliary: { turbine: 'decisive', turbine_model: 'auto' }
}

export default {
  name: 'SchemeEditor',
  props: {
    value: { type: Object, default: null },
    options: { type: Object, default: () => ({ bench: [], specimen: [], auxiliary: [] }) },
    disabled: { type: Boolean, default: false }
  },
  data() {
    return { local: this.normalize(this.value), MODE_LABELS }
  },
  computed: {
    single() {
      return (this.local.bench.model || '').startsWith('sim:')
    }
  },
  watch: {
    value(v) {
      if (JSON.stringify(v) !== JSON.stringify(this.local)) this.local = this.normalize(v)
    }
  },
  methods: {
    normalize(v) {
      const out = clone(EMPTY)
      for (const g of ['bench', 'specimen', 'auxiliary']) Object.assign(out[g], clone((v || {})[g]))
      return out
    },
    optLabel(o) {
      if (o.note) return `${o.label}（${o.note}）`
      return o.available === false ? `${o.label}（当前不可用）` : o.label
    },
    compareOptions(group) {
      const main = this.local[group].model
      return (this.options[group] || []).filter(o => !['auto', 'none', main].includes(o.value))
    },
    emit() {
      if (this.local.bench.sigma_alarm < this.local.bench.sigma_warn) this.local.bench.sigma_alarm = this.local.bench.sigma_warn
      if (this.local.specimen.sigma_alarm < this.local.specimen.sigma_warn) this.local.specimen.sigma_alarm = this.local.specimen.sigma_warn
      this.$emit('input', clone(this.local))
    }
  }
}
</script>

<style lang="scss" scoped>
.scheme {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  th, td { border-bottom: 1px solid #e6ebf1; padding: 8px 8px; text-align: left; vertical-align: top; }
  th { color: #6b7a90; font-weight: normal; white-space: nowrap; }
  .g { width: 150px; }
  .m { width: 120px; }
  .k { width: 210px; white-space: nowrap; span { margin: 0 4px; color: #6b7a90; } ::v-deep .el-input-number { width: 86px; } }
  .wide { width: 100%; min-width: 200px; }
  .hint { color: #8a96a6; font-size: 12px; margin-top: 2px; line-height: 1.4; }
  tr.inactive td { background: #fafbfc; }
}
</style>
