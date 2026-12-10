<template>
  <section :class="['models-used', { dark }]">
    <table class="used">
      <tr v-for="(m, i) in items" :key="i">
        <td class="g">{{ m.group }}</td>
        <td>{{ m.model }}</td>
        <td :class="['mode', { off: m.mode === '未判断' || m.mode === '关闭' }]">{{ m.mode }}</td>
        <td class="note">{{ m.note }}</td>
      </tr>
    </table>
  </section>
</template>

<script>
export default {
  name: 'ModelsUsed',
  props: {
    items: { type: Array, default: () => [] },
    dark: { type: Boolean, default: false }
  }
}
</script>

<style lang="scss" scoped>
.models-used {
  margin: 12px 0 16px;
  padding: 8px 14px;
  border: 1px solid #dfe5ec;
  border-radius: 8px;
  background: #f8fafc;
  font-size: 12px;
  color: #1e2b3c;
  .used { width: 100%; border-collapse: collapse;
    td { padding: 2px 10px 2px 0; vertical-align: top; }
    .g { color: #6b7a90; width: 80px; white-space: nowrap; }
    .mode { white-space: nowrap; color: #12805c; &.off { color: #8a96a6; } }
    .note { color: #8a96a6; } }
  &.dark {
    background: rgba(255, 255, 255, 0.04);
    border-color: rgba(255, 255, 255, 0.12);
    color: #dce6f2;
    .g, .note { color: #8ea2bb; }
  }
}
</style>
