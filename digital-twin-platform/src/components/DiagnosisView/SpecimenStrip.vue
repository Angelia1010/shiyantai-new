<template>
  <section :class="['specimen-strip', { dark }]">
    <div class="row">
      <div class="who">
        <span class="label">被试件</span>
        <b>{{ specimen ? specimen.name : '未指定' }}</b>
        <el-tag v-if="specimen" size="mini" :type="specimen.state === 'ready' ? 'success' : 'warning'">{{ specimen.state_text }}</el-tag>
        <span class="muted">{{ (layer.identification || {}).text }}</span>
      </div>
      <div class="models">
        <span v-if="output != null" :class="['output', { low: output < -0.02 }]">实际流量相对被试泵参照 {{ signed(output) }}</span>
      </div>
    </div>
    <table v-if="modelsUsed.length" class="used">
      <tr v-for="(m, i) in modelsUsed" :key="i">
        <td class="g">{{ m.group }}</td>
        <td>{{ m.model }}</td>
        <td :class="['mode', { off: m.mode === '未判断' || m.mode === '关闭' }]">{{ m.mode }}</td>
        <td class="note">{{ m.note }}</td>
      </tr>
    </table>
    <div v-if="specimen && specimen.state === 'learning' && coverage" class="row note">
      <i class="el-icon-loading" /> 学习中：合格健康样本 {{ coverage.samples }} 条<template v-if="coverage.missing && coverage.missing.length">，还缺 {{ coverage.missing.join('；') }}</template>
    </div>
    <div v-for="e in events" :key="e" class="row event"><i class="el-icon-magic-stick" /> {{ e }}</div>
    <div v-if="taskId" class="row feedback">
      <span class="label">这次诊断对吗？</span>
      <template v-if="feedback">
        <el-tag size="mini" type="info">{{ VERDICT_TEXT[feedback.verdict] }}</el-tag>
        <span class="muted">（{{ feedback.operator }}）</span>
        <el-button type="text" size="mini" @click="feedback = null">修改</el-button>
      </template>
      <template v-else>
        <el-button size="mini" @click="send('healthy')">确认正常</el-button>
        <el-button size="mini" @click="send('false_alarm')">误报</el-button>
        <el-button size="mini" type="danger" plain @click="send('confirmed')">确认故障</el-button>
        <el-tooltip content="反馈会标记这次的数据：正常/误报的数据参与该被试件与标准实验台数据拟合模型的学习，确认的故障数据不参与训练，作为故障案例保存" placement="top">
          <i class="el-icon-question muted" />
        </el-tooltip>
      </template>
    </div>
  </section>
</template>

<script>
import { getFeedback, sendFeedback } from '@/api/adaptive'

const VERDICT_TEXT = { confirmed: '已确认故障', false_alarm: '已标为误报', healthy: '已确认正常' }

export default {
  name: 'SpecimenStrip',
  props: {
    layer: { type: Object, required: true },
    learning: { type: Object, default: null },
    history: { type: Object, default: null },
    taskId: { type: String, default: '' },
    modelsUsed: { type: Array, default: () => [] },
    dark: { type: Boolean, default: false }
  },
  data() {
    return { feedback: null, VERDICT_TEXT }
  },
  computed: {
    specimen() { return this.layer.specimen },
    coverage() { return (this.learning && this.learning.coverage) || this.layer.learning || null },
    events() { return (this.learning && this.learning.events) || [] },
    output() {
      const ref = this.layer.flow_reference || {}
      if (ref.anchor !== 'specimen' || !ref.specimen) return null
      const obs = ref.measured
      return obs ? obs / ref.specimen - 1 : null
    }
  },
  watch: {
    taskId: { immediate: true, handler: 'loadFeedback' }
  },
  methods: {
    async loadFeedback() {
      this.feedback = null
      if (!this.taskId) return
      try {
        const fb = await getFeedback(this.taskId)
        this.feedback = fb && fb.verdict ? fb : null
      } catch (e) {
        this.feedback = null
      }
    },
    async send(verdict) {
      const r = await sendFeedback(this.taskId, verdict, '')
      this.feedback = r
      this.$message.success(`已记录：${r.verdict_text}${r.samples ? `（${r.samples} 条样本已标记）` : ''}`)
      if (r.events && r.events.length) this.$notify({ title: '自主学习', message: r.events.join('；'), type: 'success', duration: 8000 })
    },
    pct(v) { return v == null ? '—' : `${(v * 100).toFixed(2)}%` },
    signed(v) { return `${v >= 0 ? '+' : ''}${(v * 100).toFixed(2)}%` }
  }
}
</script>

<style lang="scss" scoped>
.specimen-strip {
  margin: 12px 0 16px;
  padding: 10px 14px;
  border: 1px solid #dfe5ec;
  border-radius: 8px;
  background: #f8fafc;
  font-size: 13px;
  color: #1e2b3c;
  .row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; line-height: 1.8; }
  .row + .row { margin-top: 4px; }
  .who { display: flex; align-items: center; gap: 8px; b { font-size: 14px; } }
  .label { color: #6b7a90; }
  .muted { color: #8a96a6; font-size: 12px; }
  .models { display: flex; flex-wrap: wrap; gap: 4px 14px; color: #475467; margin-left: auto; }
  .output { font-weight: 600; color: #12805c; &.low { color: #b26a00; } }
  .note { color: #6b7a90; font-size: 12px; }
  .event { color: #0b6bcb; font-size: 12px; }
  .used { width: 100%; border-collapse: collapse; margin: 4px 0; font-size: 12px;
    td { padding: 2px 10px 2px 0; vertical-align: top; }
    .g { color: #6b7a90; width: 80px; white-space: nowrap; }
    .mode { white-space: nowrap; color: #12805c; &.off { color: #8a96a6; } }
    .note { color: #8a96a6; } }
  .feedback { border-top: 1px dashed #dfe5ec; padding-top: 6px; margin-top: 6px; }
  &.dark {
    background: rgba(255, 255, 255, 0.04);
    border-color: rgba(255, 255, 255, 0.12);
    color: #dce6f2;
    .models { color: #b8c6d8; }
    .label, .note { color: #8ea2bb; }
  }
}
</style>
