<script setup lang="ts">
// 精细化筛选（独立新模块，与「上板与上涨·高活跃个股」完全隔离）。
// 数据来源：public/data/screening/<date>.json（scripts/build_screening.py 基于通达信本地日线计算）。
// 本页只做展示/搜索/排序/筛选/导出，MACD 与红柱口径由服务端统一计算，前端不重复实现。
// 默认仅加载最新已完成交易日的单日快照；历史快照仅在用户主动选择日期时加载，刷新总是回到最新交易日。
// 数据口径「每日达标、每日记录」：每个日期快照 stocks 已记录该日全部符合筛选条件的股票，
// 不做跨日期去重；first_state_date 只是连续达标起始日（辅助展示），不作为当日达标判断依据。
import { computed, onMounted, ref } from 'vue'
import type { ScreeningSnapshot, ScreeningIndex, ScreeningLatest } from '../types'
import { fmtNum } from '../lib/format'

interface DateStatus { count: number | null; error: boolean }

const snapshot = ref<ScreeningSnapshot | null>(null)
const indexDates = ref<string[]>([])
const selectedDate = ref('')
const loading = ref(false)
const loadError = ref('')
const lastRefreshAt = ref('')
const dateStatus = ref<Record<string, DateStatus>>({})
const snapshotCache = new Map<string, ScreeningSnapshot>()
let loadSeq = 0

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

/** 最新已完成交易日：优先 latest 指针，缺失时回退到索引中的最大日期 */
function resolveDefaultDate(latest: ScreeningLatest, idx: ScreeningIndex): string {
  const pointer = latest.latest ?? ''
  if (/^\d{8}$/.test(pointer)) return pointer
  const dates = idx.dates ?? []
  return dates.length ? dates[dates.length - 1] : ''
}

/** 预取单日快照，仅用于按实际数据动态标记日期列表绿/红状态 */
async function prefetchDate(date: string): Promise<void> {
  try {
    const snap = await getJson<ScreeningSnapshot>(`/data/screening/${date}.json`)
    snapshotCache.set(date, snap)
    dateStatus.value = { ...dateStatus.value, [date]: { count: snap.stocks?.length ?? 0, error: false } }
  } catch {
    dateStatus.value = { ...dateStatus.value, [date]: { count: null, error: true } }
  }
}

function prefetchAll(dates: string[]) {
  for (const d of dates) {
    if (!(d in dateStatus.value)) void prefetchDate(d)
  }
}

async function loadDate(date: string) {
  if (!date) return
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    const snap = snapshotCache.get(date) ?? await getJson<ScreeningSnapshot>(`/data/screening/${date}.json`)
    if (seq !== loadSeq) return  // 丢弃过期响应，避免不同日期数据串台
    if (snap.trade_date !== date) {
      throw new Error(`快照日期不匹配：请求 ${date}，返回 ${snap.trade_date}`)
    }
    snapshotCache.set(date, snap)
    dateStatus.value = { ...dateStatus.value, [date]: { count: snap.stocks?.length ?? 0, error: false } }
    snapshot.value = snap
    selectedDate.value = snap.trade_date  // 标题日期、数据更新时间、结果列表同源
  } catch (e) {
    if (seq !== loadSeq) return
    snapshot.value = null
    selectedDate.value = date
    loadError.value = e instanceof Error ? e.message : String(e)
    dateStatus.value = { ...dateStatus.value, [date]: { count: null, error: true } }
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

/** 手动刷新：重新拉取 latest 指针 + 索引，清空缓存并强制加载最新已完成交易日快照 */
async function refresh() {
  loadError.value = ''
  try {
    const [latest, idx] = await Promise.all([
      getJson<ScreeningLatest>('/data/screening/latest.json'),
      getJson<ScreeningIndex>('/data/screening/index.json')
    ])
    indexDates.value = idx.dates ?? []
    snapshotCache.clear()
    dateStatus.value = {}
    const target = resolveDefaultDate(latest, idx)
    if (!target) throw new Error('缺少最新交易日快照指针')
    await loadDate(target)
    prefetchAll(indexDates.value)
    lastRefreshAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  } catch (e) {
    loadError.value = e instanceof Error ? e.message : String(e)
  }
}

onMounted(async () => {
  await refresh()
})

/** 日期列表：最新在前，颜色由对应日期快照实际达标数量动态决定 */
const orderedDates = computed(() => [...indexDates.value].reverse())

function dateChipClass(d: string) {
  const st = dateStatus.value[d]
  return {
    'is-selected': d === selectedDate.value,
    'has-stocks': !!st && !st.error && (st.count ?? 0) > 0,
    'no-stocks': !!st && !st.error && st.count === 0,
    'is-error': !!st?.error,
    'is-unknown': !st
  }
}

function dateChipTitle(d: string): string {
  const st = dateStatus.value[d]
  if (!st) return `${fmtDay(d)}：加载中…`
  if (st.error) return `${fmtDay(d)}：快照加载失败`
  return `${fmtDay(d)}：${st.count} 只符合条件（点击查看详情）`
}

// 每日达标、每日记录：直接展示该日快照的全部达标股票，绝不按代码跨日期去重，
// 也绝不按 first_state_date 过滤；连续多日达标会在每个交易日各自出现。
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

    <!-- 操作区：搜索 / 状态筛选 / 刷新 / 导出 -->
    <div class="card">
      <div class="filter-bar">
        <input v-model="search" class="input" type="text" placeholder="搜索代码或名称…" />
        <select v-model="macdFilter" class="input">
          <option value="all">全部状态</option>
          <option value="crossed">已经金叉</option>
          <option value="about">即将金叉</option>
        </select>
        <button class="btn" @click="refresh">⟳ 刷新</button>
        <button class="btn secondary" @click="exportCsv">⬇ 导出 CSV</button>
        <button class="btn secondary" @click="exportThs">⬇ 导出同花顺自选</button>
        <button class="btn secondary" @click="exportThsNamed">⬇ 导出同花顺自选(含名称)</button>
      </div>

      <!-- 日历式日期列表：最新在前，绿=当日有达标股票，红=当日无达标股票 -->
      <div class="date-section">
        <div class="date-strip" role="list" aria-label="可回溯交易日">
          <button
            v-for="d in orderedDates"
            :key="d"
            type="button"
            role="listitem"
            class="date-chip num"
            :class="dateChipClass(d)"
            :aria-pressed="d === selectedDate"
            :title="dateChipTitle(d)"
            @click="loadDate(d)"
          >
            <span class="dot"></span>
            <span>{{ fmtDay(d) }}</span>
            <span v-if="dateStatus[d] && !dateStatus[d].error" class="chip-count">{{ dateStatus[d].count }}</span>
          </button>
        </div>
        <div class="date-legend muted">
          <span><i class="legend-dot has"></i>绿色：当日有符合条件股票</span>
          <span><i class="legend-dot none"></i>红色：当日无符合条件股票</span>
          <span><i class="legend-swatch"></i>橙色：当前选中</span>
          <span>日期按最新在前排列，点击切换</span>
        </div>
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
      <div v-if="snapshot" class="meta-line muted" style="font-size:11px">
        每日达标、每日记录：列表为该交易日全部达标股票，不按股票代码跨日期去重；「首次进入状态」仅作连续达标起始日辅助展示。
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
            <tr v-if="loading">
              <td colspan="11" class="muted">加载中…</td>
            </tr>
            <tr v-else-if="loadError">
              <td colspan="11" class="load-error">快照加载失败：{{ loadError }}（请点击「⟳ 刷新」重试，不能视为当日无股票）</td>
            </tr>
            <tr v-else-if="!filtered.length">
              <td colspan="11" class="muted empty-tip">{{ search || macdFilter !== 'all' ? '暂无（当前筛选条件下无匹配股票）' : '暂无（该交易日无符合条件的股票）' }}</td>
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
.date-section { margin-top: 12px; }
.date-strip {
  display: flex; gap: 6px; overflow-x: auto; padding: 2px 0 8px;
  scrollbar-width: thin; scrollbar-color: #2a3140 transparent;
}
.date-chip {
  flex: 0 0 auto; display: inline-flex; align-items: center; gap: 6px;
  padding: 6px 9px; border-radius: 6px; font-size: 12px; cursor: pointer;
  background: rgba(88, 166, 255, 0.06); border: 1px solid var(--border); color: var(--text);
}
.date-chip .dot { width: 8px; height: 8px; border-radius: 50%; flex: 0 0 auto; }
.date-chip .chip-count { font-size: 11px; opacity: 0.85; }
.date-chip.has-stocks:not(.is-selected) { border-color: rgba(34, 197, 94, 0.45); background: rgba(34, 197, 94, 0.10); }
.date-chip.has-stocks .dot { background: #22C55E; }
.date-chip.no-stocks:not(.is-selected) { border-color: rgba(255, 77, 79, 0.45); background: rgba(255, 77, 79, 0.10); }
.date-chip.no-stocks .dot { background: #FF4D4F; }
.date-chip.is-error:not(.is-selected) { border-color: rgba(245, 158, 11, 0.5); background: rgba(245, 158, 11, 0.10); }
.date-chip.is-error .dot { background: var(--warn); }
.date-chip.is-unknown .dot { background: var(--muted); }
.date-chip.is-selected {
  background: #B7410E; border: 1px solid #E06C3A; color: #fff; font-weight: 600;
  box-shadow: 0 0 0 2px rgba(183, 65, 14, 0.35);
}
.date-legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 11px; align-items: center; }
.legend-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 4px; }
.legend-dot.has { background: #22C55E; }
.legend-dot.none { background: #FF4D4F; }
.legend-swatch { display: inline-block; width: 10px; height: 10px; border-radius: 2px; background: #B7410E; margin-right: 4px; }
.meta-line { margin-top: 10px; font-size: 13px; color: #c9d1e0; }
.meta-line .sep { margin: 0 8px; color: #4a5264; }
.sortable { cursor: pointer; user-select: none; }
.sortable:hover { color: #5b9dff; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 12px; }
.badge-crossed { background: rgba(192, 57, 43, 0.16); color: #e74c3c; border: 1px solid rgba(231, 76, 60, 0.4); }
.badge-about { background: rgba(214, 137, 16, 0.16); color: #e8a33d; border: 1px solid rgba(232, 163, 61, 0.4); }
.empty-tip { padding: 18px 0 !important; text-align: center; font-size: 14px; }
.load-error { padding: 14px 8px !important; color: #FF4D4F; }
</style>
