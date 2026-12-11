import request from '@/utils/request'

/**
 * 503 标准试验台诊断模型：{ model: { name, inputs, reference, outputs: [{ column, label, structure, inputs_used,
 *   cv_error, noise, candidates, outliers }], model: { version, created, samples, data_dirs, data_stats, rejected, ... } },
 *   versions: [{ version, created, samples, builtin, active, data_dirs, errors, comparison }], job, default_dirs,
 *   collected: { count, enabled, temperature_range, first, last } }
 */
export function getModel503() {
  return request({ url: '/api/task/model503', method: 'get' })
}

/** 后台训练：dirs = 训练数据目录，includeCollected = 加入自动收集的诊断正常数据；误差不比启用版本差时自动启用 */
export function trainModel503(dirs, includeCollected) {
  return request({ url: '/api/task/model503/train', method: 'post', data: { dirs, include_collected: !!includeCollected } })
}

/** 清空自动收集的诊断正常数据 */
export function clearCollected() {
  return request({ url: '/api/task/model503/collected', method: 'delete' })
}

export function activateModel503(version) {
  return request({ url: '/api/task/model503/activate', method: 'post', data: { version } })
}

/** 诊断方案：{ scheme: { model: { version, mode, sigma_warn, sigma_alarm } }, default, options: { version: [...] }, modes } */
export function getScheme() {
  return request({ url: '/api/task/diagnosis/scheme', method: 'get' })
}

export function saveScheme(scheme) {
  return request({ url: '/api/task/diagnosis/scheme', method: 'put', data: scheme })
}

export const MODE_LABELS = { decisive: '参与结论', reference: '仅作参考', off: '关闭' }

/** 检查训练数据目录：完整路径或文件夹名 → { path, files } */
export function checkTrainDir(path) {
  return request({ url: '/api/task/model503/check-dir', method: 'post', data: { path }, silent: true })
}
