import type { Page } from '@/types/api'
import type { Bar, Batch, Directory, Inspection, Instrument } from '@/types/market'
import { ApiError } from '@/utils/errors'
import { verifyBars } from '@/utils/market'
import { http } from './client'
import { readPages } from './workflow'

export async function getDirectory(_: string, signal: AbortSignal) {
  const items: Instrument[] = []
  let total: number | undefined
  let available: boolean | undefined
  for (let page = 1; ; page++) {
    const { data } = await http.get<Directory>('/market/instruments', {
      params: { page, page_size: 5000 }, signal, timeout: 180_000,
    })
    total ??= data.total
    available ??= data.metadata_available
    if (data.scope !== 'published_ts_major' || data.metadata_available !== available
      || data.page !== page || data.total !== total || data.items.length === 0 && items.length < total) break
    items.push(...data.items)
    if (page >= data.pages || items.length >= total) {
      if (items.length === total && new Set(items.map(row => row.instrument_key)).size === total) {
        return { items, available }
      }
      break
    }
  }
  throw new ApiError({ code: 'INVALID_RESPONSE', message: '目录分页不一致，请重新查询' })
}

export async function getBars(query: string, signal: AbortSignal) {
  return verifyBars(await readPages<Bar>('/market/bars?' + query, signal), query)
}

export async function getRawBars(query: string, signal: AbortSignal) {
  const params = new URLSearchParams(query)
  const { data } = await http.get<Page<Bar>>('/market/bars', { params, signal })
  if (data.page !== Number(params.get('page')) || data.page_size !== Number(params.get('page_size'))
    || data.items.length !== Math.min(data.page_size, Math.max(0, data.total - (data.page - 1) * data.page_size))) {
    throw new ApiError({ code: 'INVALID_RESPONSE', message: '行情分页不完整' })
  }
  verifyBars(data.items, query, true)
  return data
}

export interface InventoryRow {
  month: string
  rows: number
  first_ts: string
  last_ts: string
}

export async function getInventory(_: string, signal: AbortSignal) {
  const { data } = await http.get<{ daily: InventoryRow | null; bars: InventoryRow[] }>('/market/overview', { signal })
  if (!Array.isArray(data?.bars) || !('daily' in data) || [...data.bars, ...(data.daily === null ? [] : [data.daily])]
    .some(row => !row || !Number.isSafeInteger(row.rows) || row.rows < 0 || !Number.isFinite(Date.parse(row.first_ts))
      || !Number.isFinite(Date.parse(row.last_ts)) || Date.parse(row.first_ts) > Date.parse(row.last_ts))) {
    throw new ApiError({ code: 'INVALID_RESPONSE', message: '行情概览无效' })
  }
  return data
}

export async function getInspection(key: string, signal: AbortSignal) {
  const params = new URLSearchParams(key)
  const { data } = await http.get<Inspection>('/market/inspection', { params, signal, timeout: 120_000 })
  const start = Date.parse(data.start_date), end = Date.parse(data.end_date)
  if ((['instrument_key', 'interval', 'start_date', 'end_date'] as const).some(k => data[k] !== params.get(k))
    || !Array.isArray(data.days) || !Array.isArray(data.batches)
    || data.days.length !== (end - start) / 86400000 + 1
    || data.days.some((d, i) => Date.parse(d.day) !== start + i * 86400000)
    || data.days.reduce((n, d) => n + d.actual, 0) !== data.rows) {
    throw new ApiError({ code: 'IDENTITY_MISMATCH', message: '核查对象或日期不符' })
  }
  return data
}

export async function getMaintenance(page: string, signal: AbortSignal) {
  return (await http.get<Page<Batch>>('/market/maintenance', { params: { page, page_size: 10 }, signal })).data
}
