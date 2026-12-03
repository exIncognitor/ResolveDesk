export const accessLevelLabel = { read: '只读', write: '读写' }

export function intakeExamples(catalog, state) {
  const fields = state?.entities || {}
  const workflow = state?.task?.consent && state.task.workflow
  if (workflow === 'access_request') {
    return Object.entries(catalog.resources || {}).filter(([id, item]) =>
      (!fields.resource_id?.length || fields.resource_id.includes(id)) &&
      (!fields.duration_days?.length || (fields.duration_days.length === 1 && fields.duration_days[0] >= 1 && fields.duration_days[0] <= item.max_days)) &&
      item.levels.some(level => !fields.access_level?.length || fields.access_level.includes(level))
    ).map(([id, item]) => {
      const level = fields.access_level?.find(value => item.levels.includes(value)) || item.levels[0]
      const days = fields.duration_days?.[0] || Math.min(5, item.max_days)
      return { label: item.name, detail: `${accessLevelLabel[level] || level} · ${days} 天`,
        text: `申请 ${id} 的${accessLevelLabel[level] || level}权限，使用 ${days} 天，用于查阅开发文档，请准备草稿。` }
    })
  }
  if (workflow === 'device_repair') {
    return (catalog.my_assets || []).filter(asset => asset.status === 'available' &&
      (!fields.asset_id?.length || fields.asset_id.includes(asset.id))).slice(0, 3).map(asset => ({
      label: asset.model, detail: asset.id, text: `准备本人 ${asset.id} 维修草稿，键盘卡键，重启后仍未解决。`
    }))
  }
  if (workflow === 'license_request') {
    return (catalog.licenses || []).filter(item => item.available_seats > 0 &&
      (!fields.software?.length || fields.software.some(value => value.toLowerCase() === item.product.toLowerCase()))).map(item => ({
      label: item.product, detail: `可用 ${item.available_seats} 席`,
      text: `准备 ${item.product} 席位申请，用于 Java 开发，使用 ${fields.duration_days?.[0] || 5} 天。`
    }))
  }
  return []
}
