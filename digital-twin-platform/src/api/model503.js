import request from '@/utils/request'

/**
 * 503 标准试验台诊断模型：{ model: { name, inputs, reference, outputs: [{ column, label, structure, inputs_used,
 *   cv_error, noise, candidates, outliers }], model: { version, created, samples, data_dirs, data_stats, rejected, ... } },
 *   versions: [{ version, created, samples, builtin, active, data_dirs, errors }], job, default_dirs }
 */
export function getModel503() {
  return request({ url: '/api/task/model503', method: 'get' })
}

/** 后台训练：dirs = 训练数据目录 */
export function trainModel503(dirs) {
  return request({ url: '/api/task/model503/train', method: 'post', data: { dirs } })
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
