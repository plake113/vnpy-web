import type { Page } from '@/types/api'
import type { Bar, Directory, Instrument } from '@/types/market'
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
  verifyBars(data.items, query)
  return data
}
