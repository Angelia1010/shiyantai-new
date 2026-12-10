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
        </tr>
      </thead>
      <tbody>
        <tr>
          <td class="g"><b>{{ name || '诊断模型' }}</b><div class="hint">供油流量1-2、回油流量1-2</div></td>
          <td>
            <el-select v-model="local.model.version" size="mini" class="wide" :disabled="disabled" @change="emit">
              <el-option v-for="o in options.version || []" :key="String(o.value)" :label="optLabel(o)" :value="o.value" />
            </el-select>
          </td>
          <td class="m">
            <el-select v-model="local.model.mode" size="mini" :disabled="disabled" @change="emit">
              <el-option v-for="(label, value) in MODE_LABELS" :key="value" :label="label" :value="value" />
            </el-select>
          </td>
          <td class="k">
            <el-input-number v-model="local.model.sigma_warn" size="mini" :min="1" :max="20" :step="0.5" controls-position="right"
                             :disabled="disabled" @change="emit" />
            <span>/</span>
            <el-input-number v-model="local.model.sigma_alarm" size="mini" :min="1" :max="20" :step="0.5" controls-position="right"
                             :disabled="disabled" @change="emit" />
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<script>
import { MODE_LABELS } from '@/api/model503'

function clone(v) {
  return JSON.parse(JSON.stringify(v || {}))
}

const EMPTY = { model: { version: 'active', mode: 'decisive', sigma_warn: 4, sigma_alarm: 7 }}

export default {
  name: 'SchemeEditor',
  props: {
    value: { type: Object, default: null },
    options: { type: Object, default: () => ({ version: [] }) },
    name: { type: String, default: '' },
    disabled: { type: Boolean, default: false }
  },
  data() {
    return { local: this.normalize(this.value), MODE_LABELS }
  },
  watch: {
    value(v) {
      if (JSON.stringify(v) !== JSON.stringify(this.local)) this.local = this.normalize(v)
    }
  },
  methods: {
    normalize(v) {
      const out = clone(EMPTY)
      Object.assign(out.model, clone((v || {}).model))
      return out
    },
    optLabel(o) {
      return o.available === false ? `${o.label}（当前不可用）` : o.label
    },
    emit() {
      if (this.local.model.sigma_alarm < this.local.model.sigma_warn) this.local.model.sigma_alarm = this.local.model.sigma_warn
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
  .g { width: 190px; }
  .m { width: 120px; }
  .k { width: 210px; white-space: nowrap; span { margin: 0 4px; color: #6b7a90; } ::v-deep .el-input-number { width: 86px; } }
  .wide { width: 100%; min-width: 200px; }
  .hint { color: #8a96a6; font-size: 12px; margin-top: 2px; line-height: 1.4; }
}
</style>
