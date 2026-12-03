import request from '@/utils/request'

const BASE = '/api/task/adaptive'

/**
 * 两层模型与被试件：{ bench, bench_candidate, bench_versions, specimens: [{ id, name, model_code, serial, state, state_text,
 *   directories, channel_map, samples, trainable, coverage, active, candidate }], current_specimen, channels, job }
 */
export function getAdaptiveStatus() {
  return request({ url: `${BASE}/status`, method: 'get' })
}

/** 被试件详情：样本、覆盖度、模型版本、基准曲线 */
export function getSpecimen(id) {
  return request({ url: `${BASE}/specimens/${encodeURIComponent(id)}`, method: 'get' })
}

export function createSpecimen(data) {
  return request({ url: `${BASE}/specimens`, method: 'post', data })
}

export function updateSpecimen(id, data) {
  return request({ url: `${BASE}/specimens/${encodeURIComponent(id)}`, method: 'put', data })
}

export function deleteSpecimen(id) {
  return request({ url: `${BASE}/specimens/${encodeURIComponent(id)}`, method: 'delete' })
}

/** 后台导入已有数据：path = 数据目录；trusted = 这些都是正常数据（直接作为健康样本） */
export function importSpecimenData(id, path, trusted) {
  return request({ url: `${BASE}/specimens/${encodeURIComponent(id)}/import`, method: 'post', data: { path, trusted } })
}

export function buildSpecimenModel(id) {
  return request({ url: `${BASE}/specimens/${encodeURIComponent(id)}/build`, method: 'post' })
}

/** 被试件维修后重新学习 */
export function resetSpecimen(id) {
  return request({ url: `${BASE}/specimens/${encodeURIComponent(id)}/reset`, method: 'post' })
}

export function buildBenchModel() {
  return request({ url: `${BASE}/bench/build`, method: 'post' })
}

/** 启用某个模型版本（确认候选版本或回滚） */
export function activateModel(modelId) {
  return request({ url: `${BASE}/models/${modelId}/activate`, method: 'post' })
}

export function rejectModel(modelId) {
  return request({ url: `${BASE}/models/${modelId}/reject`, method: 'post' })
}

/** 样本：{ excluded?, label?: '' | 'healthy' | 'fault' } */
export function updateSample(sampleId, data) {
  return request({ url: `${BASE}/samples/${sampleId}`, method: 'put', data })
}

/** 在台被试件（试验台实时/自动诊断用） */
export function setCurrentSpecimen(specimenId) {
  return request({ url: `${BASE}/current`, method: 'put', data: { specimen_id: specimenId || null } })
}

/** 对诊断报告的反馈：verdict = confirmed（确认故障）| false_alarm（误报）| healthy（确认正常） */
export function sendFeedback(taskId, verdict, note) {
  return request({ url: `/api/task/tasks/${encodeURIComponent(taskId)}/feedback`, method: 'post', data: { verdict, note } })
}

export function getFeedback(taskId) {
  return request({ url: `/api/task/tasks/${encodeURIComponent(taskId)}/feedback`, method: 'get', silent: true })
}

/**
 * 诊断方案：{ scheme: { bench: {model, mode, sigma_warn, sigma_alarm, compare}, specimen: {...}, auxiliary: {turbine} },
 *   options: { bench: [{value, label, available}], specimen: [...] }, modes }
 */
export function getScheme() {
  return request({ url: '/api/task/diagnosis/scheme', method: 'get' })
}

export function saveScheme(scheme) {
  return request({ url: '/api/task/diagnosis/scheme', method: 'put', data: scheme })
}

export const MODE_LABELS = { decisive: '参与结论', reference: '仅作参考', off: '关闭' }

export const STATE_TAG = { learning: 'warning', ready: 'success' }
export const STATUS_TEXT = { active: '启用中', candidate: '待确认', archived: '已归档', rejected: '未采用' }
export const STATUS_TAG = { active: 'success', candidate: 'warning', archived: 'info', rejected: 'danger' }
export const TRIGGER_TEXT = { auto: '自动', manual: '手动', import: '导入' }
