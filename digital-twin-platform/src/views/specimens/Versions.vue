<template>
  <el-table :data="rows" size="small" class="versions">
    <el-table-column label="版本" width="70"><template slot-scope="{ row }">v{{ row.version }}</template></el-table-column>
    <el-table-column label="状态" width="90">
      <template slot-scope="{ row }"><el-tag size="mini" :type="STATUS_TAG[row.status]">{{ STATUS_TEXT[row.status] }}</el-tag></template>
    </el-table-column>
    <el-table-column label="来源" width="70"><template slot-scope="{ row }">{{ TRIGGER_TEXT[row.trigger] || row.trigger }}</template></el-table-column>
    <el-table-column label="建立时间" width="160"><template slot-scope="{ row }">{{ time(row.created_at) }}</template></el-table-column>
    <el-table-column label="样本" width="70"><template slot-scope="{ row }">{{ (row.summary || {}).samples }}</template></el-table-column>
    <el-table-column label="说明" min-width="200" show-overflow-tooltip>
      <template slot-scope="{ row }">{{ describe(row) }}</template>
    </el-table-column>
    <el-table-column label="" width="90" align="right">
      <template slot-scope="{ row }">
        <el-button v-if="row.status === 'archived' || row.status === 'candidate'" type="text" size="mini" @click="$emit('activate', row)">
          {{ row.status === 'candidate' ? '启用' : '切回' }}
        </el-button>
      </template>
    </el-table-column>
  </el-table>
</template>

<script>
import { STATUS_TAG, STATUS_TEXT, TRIGGER_TEXT } from '@/api/adaptive'

export default {
  name: 'Versions',
  props: { rows: { type: Array, default: () => [] }},
  data() { return { STATUS_TAG, STATUS_TEXT, TRIGGER_TEXT } },
  methods: {
    time(ms) { return ms ? new Date(ms).toLocaleString('zh-CN', { hour12: false }) : '—' },
    describe(row) {
      const s = row.summary || {}
      const parts = []
      if (s.flow) parts.push(`每转流量误差 ${(s.flow.error * 100).toFixed(2)}%`)
      if (s.outputs) parts.push(s.outputs.map(o => `${o.column} ${o.relative ? (o.error * 100).toFixed(2) + '%' : (o.error * 1000).toFixed(1) + ' kPa'}`).join('，'))
      return parts.concat(row.notes || []).join('；')
    }
  }
}
</script>

<style scoped>
.versions { width: 100%; }
</style>
