<script setup lang="ts">
// 精细化筛选（独立新模块，与「上板与上涨·高活跃个股」完全隔离）。
// 数据来源：public/data/screening/<date>.json（scripts/build_screening.py 基于通达信本地日线计算）。
// 本页只做展示/搜索/排序/筛选/导出，MACD 与红柱口径由服务端统一计算，前端不重复实现。
import { computed, onMounted, ref } from 'vue'
import type { ScreeningSnapshot, ScreeningIndex, ScreeningLatest } from '../types'
import { fmtNum } from '../lib/format'

const snapshot = ref<ScreeningSnapshot | null>(null)
const indexDates = ref<string[]>([])
const latestInfo = ref<ScreeningLatest | null>(null)
const selectedDate = ref('')
const loading = ref(false)
const loadError = ref('')
const lastRefreshAt = ref('')

const search = ref('')
const macdFilter = ref<'all' | 'crossed' | 'about'>('all')
const sortKey = ref<'amount' | 'change_pct' | 'red_bar_days' | 'dif_dea_diff'>('amount')
const sortDir = ref<-1 | 1>(-1)

async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { cache: 'no-cache' })
  if (!res.ok) throw new Error(`${url} -> HTTP ${res.status}`)
  return res.json() as Promise<T>
}

function fmtDay(d: string): string {
  if (!/^\d{8}$/.test(d)) return d
  return `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}`
}

async function loadDate(date: string) {
  if (!date) return
  loading.value = true
  loadError.value = ''
  try {
    snapshot.value = await getJson<ScreeningSnapshot>(`/data/screening/${date}.json`)
    selectedDate.value = date
  } catch (e) {
    snapshot.value = null
    loadError.value = e instanceof Error ? e.message : String(e)
  } finally {
    loading.value = false
  }
}

/** 手动刷新：重新拉取 latest 指针 + 索引，并刷新当前日期快照 */
async function refresh() {
  lastRefreshAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  try {
    const [latest, idx] = await Promise.all([
      getJson<ScreeningLatest>('/data/screening/latest.json'),
      getJson<ScreeningIndex>('/data/screening/index.json')
    ])
    latestInfo.value = latest
    indexDates.value = idx.dates ?? []
    const target = latest.latest ?? selectedDate.value
    if (target && target !== selectedDate.value) await loadDate(target)
    else if (target) await loadDate(target)
  } catch (e) {
    loadError.value = e instanceof Error ? e.message : String(e)
  }
}

onMounted(async () => {
  await refresh()
})

const rows = computed(() => snapshot.value?.stocks ?? [])

const filtered = computed(() => {
  let list = rows.value
  const kw = search.value.trim().toLowerCase()
  if (kw) {
    list = list.filter((r) => r.code.toLowerCase().includes(kw) || r.name.toLowerCase().includes(kw))
  }
  if (macdFilter.value !== 'all') {
    list = list.filter((r) => r.macd_status === macdFilter.value)
  }
  const k = sortKey.value
  const dir = sortDir.value
  return [...list].sort((a, b) => {
    const va = a[k] ?? 0
    const vb = b[k] ?? 0
    return (va - vb) * dir
  })
})

function toggleSort(k: typeof sortKey.value) {
  if (sortKey.value === k) sortDir.value = sortDir.value === -1 ? 1 : -1
  else {
    sortKey.value = k
    sortDir.value = -1
  }
}

function sortMark(k: typeof sortKey.value): string {
  if (sortKey.value !== k) return ''
  return sortDir.value === -1 ? '↓' : '↑'
}

const crossedCount = computed(() => rows.value.filter((r) => r.macd_status === 'crossed').length)
const aboutCount = computed(() => rows.value.filter((r) => r.macd_status === 'about').length)

function statusLabel(s: 'crossed' | 'about'): string {
  return s === 'crossed' ? '已经金叉' : '即将金叉'
}

// ---- 导出（独立文件名，绝不覆盖高活跃个股的导出）----
function download(filename: string, content: string, mime: string) {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

/** 导出同花顺自选清单（TXT，每行一个 6 位代码；独立文件名） */
function exportThs() {
  const list = filtered.value
  const date = snapshot.value?.trade_date ?? ''
  if (!list.length) {
    window.alert('当前筛选结果为空，不导出')
    return
  }
  const txt = list.map((s) => s.code.slice(-6)).join('\n') + '\n'
  download(`精细化筛选_同花顺自选_${date}.txt`, txt, 'text/plain;charset=utf-8')
}

/** 导出带名称的同花顺自选清单（TXT，每行「6位代码<TAB>股票名称」；独立文件名） */
function exportThsNamed() {
  const list = filtered.value
  const date = snapshot.value?.trade_date ?? ''
  if (!list.length) {
    window.alert('当前筛选结果为空，不导出')
    return
  }
  const txt = list.map((s) => `${s.code.slice(-6)}\t${s.name}`).join('\n') + '\n'
  download(`精细化筛选_同花顺自选含名称_${date}.txt`, txt, 'text/plain;charset=utf-8')
}

/** 导出完整 CSV（UTF-8 BOM，代码保留前导零；独立文件名） */
function exportCsv() {
  const list = filtered.value
  const date = snapshot.value?.trade_date ?? ''
  if (!list.length) {
    window.alert('当前筛选结果为空，不导出')
    return
  }
  const esc = (s: string) => `"${s.replace(/"/g, '""')}"`
  let csv = '﻿交易日期,证券代码,股票名称,收盘价,涨跌幅,成交额(亿元),MACD状态,DIF,DEA,DIF-DEA,连续红柱天数,首次进入状态日期\n'
  for (const r of list) {
    csv += `${date},="${r.code.slice(-6)}",${esc(r.name)},${r.close},${r.change_pct},${r.amount},${statusLabel(r.macd_status)},${r.dif},${r.dea},${r.dif_dea_diff},${r.red_bar_days},${fmtDay(r.first_state_date)}\n`
  }
  download(`精细化筛选_${date}.csv`, csv, 'text/csv;charset=utf-8')
}
</script>

<template>
  <div class="page">
    <h1 class="page-title">🎯 精细化筛选 · <span class="num">{{ snapshot ? fmtDay(snapshot.trade_date) : '—' }}</span></h1>
    <p class="page-desc">日线MACD即将金叉/已经金叉 + 成交金额连续≥3日红柱（两项同时满足）· 沪深京 A 股 · 与高活跃个股模块相互独立</p>

    <!-- 操作区：搜索 / 状态筛选 / 日期选择 / 刷新 / 导出 -->
    <div class="card">
      <div class="filter-bar">
        <input v-model="search" class="input" type="text" placeholder="搜索代码或名称…" />
        <select v-model="macdFilter" class="input">
          <option value="all">全部状态</option>
          <option value="crossed">已经金叉</option>
          <option value="about">即将金叉</option>
        </select>
        <select v-model="selectedDate" class="input" @change="loadDate(selectedDate)">
          <option v-for="d in [...indexDates].reverse()" :key="d" :value="d">{{ fmtDay(d) }}</option>
        </select>
        <button class="btn" @click="refresh">⟳ 刷新</button>
        <button class="btn secondary" @click="exportCsv">⬇ 导出 CSV</button>
        <button class="btn secondary" @click="exportThs">⬇ 导出同花顺自选</button>
        <button class="btn secondary" @click="exportThsNamed">⬇ 导出同花顺自选(含名称)</button>
      </div>
      <div v-if="snapshot" class="meta-line">
        <span>符合 <strong class="num">{{ filtered.length }}</strong> / {{ snapshot.count }} 只</span>
        <span class="sep">｜</span>
        <span>已经金叉 <strong class="num">{{ crossedCount }}</strong> · 即将金叉 <strong class="num">{{ aboutCount }}</strong></span>
        <span class="sep">｜</span>
        <span>参评 {{ snapshot.evaluated }}/{{ snapshot.pool_total }} 只</span>
        <span class="sep">｜</span>
        <span>数据更新：{{ snapshot.generated_at }}</span>
        <span v-if="lastRefreshAt" class="sep">｜</span>
        <span v-if="lastRefreshAt">页面刷新：{{ lastRefreshAt }}</span>
      </div>
      <div v-if="snapshot" class="meta-line muted" style="font-size:11px">
        口径：{{ snapshot.criteria?.macd }}；{{ snapshot.criteria?.red_bars }}；{{ snapshot.criteria?.relation }}。来源：{{ snapshot.source }}
      </div>
    </div>

    <!-- 结果列表 -->
    <div class="card" style="margin-top:14px">
      <div class="table-wrap">
        <table class="data">
          <thead>
            <tr>
              <th>代码</th>
              <th>名称</th>
              <th class="num">收盘价</th>
              <th class="num sortable" @click="toggleSort('change_pct')">涨跌幅{{ sortMark('change_pct') }}</th>
              <th class="num sortable" @click="toggleSort('amount')">成交额(亿){{ sortMark('amount') }}</th>
              <th>MACD状态</th>
              <th class="num">DIF</th>
              <th class="num">DEA</th>
              <th class="num sortable" @click="toggleSort('dif_dea_diff')">DIF-DEA{{ sortMark('dif_dea_diff') }}</th>
              <th class="num sortable" @click="toggleSort('red_bar_days')">连续红柱{{ sortMark('red_bar_days') }}</th>
              <th>首次进入状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in filtered" :key="r.code">
              <td class="num">{{ r.code }}</td>
              <td>{{ r.name }}</td>
              <td class="num">{{ fmtNum(r.close, 2) }}</td>
              <td class="num" :class="r.change_pct > 0 ? 'up' : r.change_pct < 0 ? 'down' : ''">{{ r.change_pct > 0 ? '+' : '' }}{{ fmtNum(r.change_pct, 2) }}%</td>
              <td class="num">{{ fmtNum(r.amount, 2) }}</td>
              <td>
                <span class="badge" :class="r.macd_status === 'crossed' ? 'badge-crossed' : 'badge-about'">{{ statusLabel(r.macd_status) }}</span>
              </td>
              <td class="num">{{ fmtNum(r.dif, 4) }}</td>
              <td class="num">{{ fmtNum(r.dea, 4) }}</td>
              <td class="num">{{ fmtNum(r.dif_dea_diff, 4) }}</td>
              <td class="num">{{ r.red_bar_days }}</td>
              <td class="num">{{ fmtDay(r.first_state_date) }}</td>
            </tr>
            <tr v-if="!filtered.length && !loading">
              <td colspan="11" class="muted">{{ loadError ? '加载失败：' + loadError : '该交易日无符合筛选条件的股票' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="muted" style="font-size:11px; margin-top:6px">
        导出说明：同花顺自选清单为 TXT（每行一个 6 位代码），另提供「含名称」TXT（每行「6位代码&lt;TAB&gt;股票名称」）；CSV 采用 UTF-8 BOM，证券代码以 ="xxxxxx" 保留前导零。以上均为独立文件，与高活跃个股导出不冲突。本模块仅作客观数据展示，不构成投资建议。
      </p>
    </div>
  </div>
</template>

<style scoped>
.filter-bar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.input {
  background: #131820; border: 1px solid #2a3140; color: #e6e9ef; border-radius: 6px;
  padding: 7px 10px; font-size: 13px; min-width: 150px;
}
select.input { min-width: 120px; }
.meta-line { margin-top: 10px; font-size: 13px; color: #c9d1e0; }
.meta-line .sep { margin: 0 8px; color: #4a5264; }
.sortable { cursor: pointer; user-select: none; }
.sortable:hover { color: #5b9dff; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 12px; }
.badge-crossed { background: rgba(192, 57, 43, 0.16); color: #e74c3c; border: 1px solid rgba(231, 76, 60, 0.4); }
.badge-about { background: rgba(214, 137, 16, 0.16); color: #e8a33d; border: 1px solid rgba(232, 163, 61, 0.4); }
</style>
