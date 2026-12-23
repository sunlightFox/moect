import {useCallback, useEffect, useMemo, useRef, useState} from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import {ArrowLeft, Bot, ChevronLeft, ChevronRight, Download, FileText, Plus, Search, Sparkles, UserMinus} from 'lucide-react'
import {Button} from '@/components/ui/button'
import {Input} from '@/components/ui/input'
import {toast} from '@/components/ui/toast'
import {Dialog, DialogContent, DialogTitle} from '@/components/ui/dialog'
import {Avatar, AvatarFallback, AvatarImage} from '@/components/ui/avatar'
import {call} from './native'
import {LocalMediaPreview} from './LocalMediaPreview'

export type BkRole = 'customer' | 'supplier'
const ROLE_LABEL: Record<BkRole, string> = {customer: '客户', supplier: '供应商'}
const REGION_LABEL: Record<string, string> = {hk: '香港', mo: '澳门', '': '未标记地区'}

const report = (error: any) => toast.error('操作未完成', {description: error?.message || String(error), duration: Infinity})
const money = (value: any, symbol = '¥') =>
  value === null || value === undefined ? '—' : `${symbol}${Number(value).toLocaleString('zh-CN')}`
const signedMoney = (value: number, symbol = '¥') =>
  value > 0 ? '+' + money(value, symbol)
    : value < 0 ? '-' + money(Math.abs(value), symbol) : money(0, symbol)

const dateTime = (ts: number) => ts ? new Date(ts * 1000).toLocaleString('zh-CN', {hour12: false}) : '从未'
const msgId = (m: any) => `${m.shard}:${m.local_id}:${m.server_id}`
const recognitionStatus = (contact: any, progress: any) =>
  progress?.[contact.id] || contact.recognition_status === 'recognizing'
    ? 'recognizing'
    : contact.recognition_status === 'unrecognized'
      || (!contact.recognition_status && !contact.last_analyzed_at)
      ? 'unrecognized' : 'recognized'
const STATUS_LABEL: Record<string, string> = {
  unrecognized: '未识别', recognizing: '识别中', recognized: '已识别'}


function BkAvatar({name, url, className = 'w-10 h-10'}:
  {name?: string, url?: string, className?: string}) {
  return <Avatar className={`${className} rounded-full shrink-0`}>
    {url && <AvatarImage src={url}/>}
    <AvatarFallback className="rounded-full bg-primary/10 text-primary font-semibold">
      {(name || '?')[0]}</AvatarFallback>
  </Avatar>
}


function shiftDay(day: string, delta: number) {
  const date = new Date(day + 'T00:00:00')
  date.setDate(date.getDate() + delta)
  return date.toLocaleDateString('sv-SE')
}

function DateSwitcher({day, run}: {day?: string, run: any}) {
  if (!day) return null
  const todayStr = new Date().toLocaleDateString('sv-SE')
  const setDay = (next: string) =>
    void run('settings', 'bookkeeping_save_settings', {settings: {bookkeeping_date: next}})
  return <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
    记账日期
    <Button size="sm" variant="ghost" className="h-7 w-7 p-0" aria-label="前一天"
      onClick={() => setDay(shiftDay(day, -1))}><ChevronLeft className="w-4 h-4"/></Button>
    <Input className="w-36 h-7 text-xs" type="date" value={day} aria-label="记账日期"
      onChange={e => e.target.value && setDay(e.target.value)}/>
    <Button size="sm" variant="ghost" className="h-7 w-7 p-0" aria-label="后一天"
      onClick={() => setDay(shiftDay(day, 1))}><ChevronRight className="w-4 h-4"/></Button>
    {day !== todayStr && <Button size="sm" variant="ghost" className="h-7 text-xs"
      onClick={() => setDay(todayStr)}>回到今天</Button>}
  </span>
}

// Shared state fetch: every bookkeeping page mounts its own hook and
// used to re-request the full state (all bills re-rendered server
// side) on each mount. Concurrent/recent mounts share one request.
let stateCache: {at: number, promise: Promise<any>} | null = null
function fetchState(force = false) {
  const now = Date.now()
  if (!force && stateCache && now - stateCache.at < 1500)
    return stateCache.promise
  const promise = call('bookkeeping_state')
  stateCache = {at: now, promise}
  promise.catch(() => { if (stateCache?.promise === promise) stateCache = null })
  return promise
}


// Background recognition watcher: recognition runs on backend
// threads, so switching menus (unmounting this page) must not
// interrupt it or lose the completion notice.  This module-level
// poller survives page unmounts, toasts when a job finishes
// wherever the user currently is, and tells mounted bookkeeping
// pages to reload their bills/list.
const seenFinishedJobs = new Set<string>()
const knownRunningJobs = new Set<string>()
let jobWatcherTimer: number | null = null
let jobWatcherPrimed = false

function toastJobDone(job: any) {
  const r = job.result || {}
  if (job.status === 'failed') {
    toast.error(`${job.label || '识别'}失败`,
      {description: job.error || '请回到客户/供应商列表重试', duration: Infinity})
    return
  }
  if (job.kind === 'parse_all') {
    toast.success(`解析出账完成：成功 ${r.succeeded ?? 0}/${r.sessions ?? 0} 个会话，新增 ${r.bills_recorded ?? 0} 笔账`,
      (r.failures?.length || r.sync_error || r.failed_batches?.length) ? {description: [
        r.failures?.length ? `失败：${r.failures.join('、')}` : '',
        r.failed_batches?.length ? `⚠ ${r.failed_batches.length} 批识别失败（状态未识别，再解析先清旧账重跑）：${r.failed_batches.join('、')}` : '',
        r.sync_error ? `同步失败（已按上次快照解析）：${r.sync_error}` : '',
      ].filter(Boolean).join('；')} : undefined)
  } else if (job.kind === 'analyze_all') {
    toast.success(`批量识别完成，共 ${r.found ?? 0} 行账目`,
      (r.failed || r.failed_batches || r.pairing_error) ? {description: [
        r.failed ? `${r.failed} 个会话失败` : '',
        r.failed_batches ? `⚠ ${r.failed_batches} 批识别失败（状态未识别，再点识别先清旧账重跑）` : '',
        r.review?.reviewed ? `AI已自动复查修正 ${r.review.reviewed} 笔` : '',
        r.pairing_error ? `AI配对失败（账已保留）：${r.pairing_error}` : '',
      ].filter(Boolean).join('；')} : undefined)
  } else if (job.kind === 'analyze_message') {
    toast.success(r.bills_recorded
      ? `这一条已重新识别出账：${r.found ?? 0} 行`
      : '这一条两次识别都没有账，已标记为已确认无账')
  } else if (job.kind === 'supplement') {
    toast.success('已按补充重新出账')
  } else {
    toast.success(r.no_new_messages ? '没有新消息' : '识别完成',
      {description: r.no_new_messages ? undefined :
        `出账 ${r.bills_recorded ?? 0} 张、${r.found ?? 0} 行` +
        (r.problems ? `，${r.problems} 处待核对` : '') +
        (r.failed_batches?.length ? `；⚠ ${r.failed_batches.length} 批识别失败（状态未识别，再点识别先清旧账重跑）` : '') +
        (r.review?.reviewed ? `；AI已自动复查修正 ${r.review.reviewed} 笔` : '')})
  }
}

let serverAutoWasRunning = false
let serverAutoPrimed = false

async function pollJobsOnce() {
  let progress: any = null
  try {
    progress = await call('bookkeeping_progress')
  } catch { return true }  // transient failure: keep watching, not stop
  const jobs: any[] = progress.analyze_jobs || []
  // Server auto-run （开微信→点登录→等手机确认→识别→关微信） also
  // runs in the background; toast its outcome wherever the user is.
  const auto = progress.server_auto
  if (auto) {
    if (auto.running) {
      if (!serverAutoWasRunning && serverAutoPrimed
          && auto.step === 'wait_confirm') {
        toast.info('服务器自动运行：请在手机上确认微信登录')
      }
      serverAutoWasRunning = true
    } else if (serverAutoWasRunning) {
      serverAutoWasRunning = false
      if (auto.last_error) {
        toast.error('服务器自动运行失败',
          {description: auto.last_error, duration: Infinity})
      } else {
        toast.success('服务器自动运行完成',
          {description: auto.last_result || undefined})
      }
      stateCache = null
      window.dispatchEvent(new Event('bk-jobs-done'))
    }
    serverAutoPrimed = true
  }
  // Push live progress to any mounted bookkeeping page so 识别中 x/y批
  // and running buttons update instead of freezing at mount time.
  window.dispatchEvent(new CustomEvent('bk-jobs-progress', {detail: progress}))
  let anyRunning = false
  let anyFinished = false
  for (const job of jobs) {
    if (job.status === 'running') {
      anyRunning = true
      knownRunningJobs.add(job.id)
    } else if (!seenFinishedJobs.has(job.id)) {
      seenFinishedJobs.add(job.id)
      // Toast completions we watched run (or that just finished);
      // older finished jobs found on first mount stay silent.
      if (knownRunningJobs.has(job.id)
          || (jobWatcherPrimed
            && Date.now() / 1000 - (job.finished_at || 0) < 180)) {
        anyFinished = true
        toastJobDone(job)
      }
      knownRunningJobs.delete(job.id)
    }
  }
  jobWatcherPrimed = true
  if (anyFinished) {
    stateCache = null
    window.dispatchEvent(new Event('bk-jobs-done'))
  }
  return anyRunning || !!progress.server_auto?.running
}

function ensureJobWatcher() {
  if (jobWatcherTimer !== null) return
  // Poll fast while a job runs, slowly when idle so a job started
  // elsewhere (21:30 定时解析) is still noticed and toasted.
  const tick = async () => {
    const running = await pollJobsOnce()
    jobWatcherTimer = window.setTimeout(() => void tick(),
      running ? 1000 : 5000)
  }
  jobWatcherTimer = window.setTimeout(() => void tick(), 0)
}

function noteJobStarted(result: any) {
  if (!result?.job_id) return false
  knownRunningJobs.add(result.job_id)
  ensureJobWatcher()
  return true
}

const runningJobFor = (data: any, contactId?: string) =>
  (data?.analyze_jobs || []).find((j: any) => j.status === 'running'
    && (!contactId || (j.targets || []).includes(contactId)))

function useBookkeeping() {
  const [data, setData] = useState<any>(null)
  const [busy, setBusy] = useState('')
  const reload = useCallback(async () => {
    try { setData(await fetchState(true)) } catch (e) { report(e) }
  }, [])
  // Recognition progress poll: tiny payload, merged into local data
  // instead of reloading the whole state every two seconds.
  const pollProgress = useCallback(async () => {
    try {
      const result = await call('bookkeeping_progress')
      setData((prev: any) => prev
        ? {...prev, analyze_progress: result.analyze_progress,
           analyze_jobs: result.analyze_jobs,
           server_auto: result.server_auto} : prev)
    } catch { /* progress is best-effort */ }
  }, [])
  useEffect(() => {
    fetchState().then(setData).catch(report)
    // Restore running-job state after switching back to this menu,
    // and refresh bills/list when a background job finishes.
    ensureJobWatcher()
    void pollProgress()
    const onDone = () => void reload()
    const onProgress = (event: any) => setData((prev: any) => prev
      ? {...prev, analyze_progress: event.detail?.analyze_progress,
         analyze_jobs: event.detail?.analyze_jobs,
         server_auto: event.detail?.server_auto} : prev)
    window.addEventListener('bk-jobs-done', onDone)
    window.addEventListener('bk-jobs-progress', onProgress)
    return () => {
      window.removeEventListener('bk-jobs-done', onDone)
      window.removeEventListener('bk-jobs-progress', onProgress)
    }
  }, [pollProgress, reload])
  const run = useCallback(async (label: string, action: string, payload: any = {}) => {
    setBusy(label)
    try {
      const result = await call(action, payload)
      noteJobStarted(result)
      stateCache = null  // mutations invalidate the shared fetch
      if (result?.bills) setData(result)
      else if (result?.state?.bills) setData(result.state)
      return result
    } catch (e) { report(e); return null } finally { setBusy('') }
  }, [])
  return {data, setData, busy, reload, run, pollProgress}
}

async function exportAndOpen(payload: any) {
  try {
    const result = await call('bookkeeping_export', payload)
    toast.success('账单已导出', {description: result.path})
    await call('open_bookkeeping', {path: result.path})
  } catch (e) { report(e) }
}

function RegionTag({region}: {region: string}) {
  const style = region === 'hk'
    ? 'bg-[#e8eef5] text-[#576b95] dark:bg-[#576b95]/20'
    : region === 'mo'
      ? 'bg-[#fff3e0] text-[#d97c06] dark:bg-[#d97c06]/20'
      : 'bg-black/[0.05] text-muted-foreground dark:bg-white/[0.08]'
  return <span className={`text-[11px] font-medium px-2 py-0.5 rounded ${style}`}>
    {REGION_LABEL[region] || region}</span>
}

/** Android bill card: region tag + 产品|计算|金额 table + 总数 + problems,
 *  with 补充 / 修改 / 作废. Special product rows are dark green. */
export function BillCard({bill, symbol, run, busy, products, plain = false}:
  {bill: any, symbol: string, run: any, busy: string, products: any[],
   plain?: boolean}) {
  const [expanded, setExpanded] = useState(false)
  const [editing, setEditing] = useState(false)
  const [supplementing, setSupplementing] = useState(false)
  const [suppText, setSuppText] = useState('')
  const [draft, setDraft] = useState<any[]>([])
  const [draftRegion, setDraftRegion] = useState(bill.region || 'hk')
  const suggested = bill.ai_match_suggestion
  const startEdit = () => {
    setDraft(bill.items.map((i: any) => ({
      name: i.name,
      amount: String(i.unit_price ?? i.amount ?? ''),
    })))
    setDraftRegion(bill.region || 'hk')
    setEditing(true)
  }
  const saveEdit = async () => {
    const result = await run('edit-' + bill.id, 'bookkeeping_edit_bill', {
      id: bill.id, region: draftRegion,
      items: draft.filter(d => d.name.trim()).map(d => ({
        name: d.name.trim(), amount: d.amount === '' ? null : Number(d.amount)})),
    })
    if (result) setEditing(false)
  }
  const supplement = async () => {
    if (!suppText.trim()) { toast.error('先写补充说明'); return }
    const result = await run('supp-' + bill.id, 'bookkeeping_supplement',
      {id: bill.id, text: suppText.trim()})
    if (result) { setSupplementing(false); setSuppText('')
      toast.info(result.already_running ? '正在识别中…' : '已在后台重新出账，可切换菜单') }
  }
  const row = (name: string, calc: string, amount: any, cls = '', bold = false, indent = false) =>
    <div className={`grid grid-cols-[minmax(3.5rem,auto)_minmax(3rem,auto)_minmax(3.5rem,auto)] justify-start gap-x-5 items-baseline px-1.5 py-1 rounded ${indent ? 'pl-5' : ''} ${cls}`}>
      <span className={`truncate ${bold ? 'font-semibold' : ''}`}>{name}</span>
      <span className="text-right text-[13px]">{calc}</span>
      <span className={`text-right ${bold ? 'font-semibold' : ''}`}>
        {typeof amount === 'string' ? amount : money(amount, symbol)}</span>
    </div>
  return <section className={`settings-card !py-4 ${bill.void || bill.dup_suppressed ? 'opacity-70' : ''}`}>
    <div className="flex items-center gap-2 mb-2">
      <RegionTag region={bill.region}/>
      <span className="text-xs text-muted-foreground">
        {bill.display} · {bill.date}{bill.edited ? ' · 已修改' : ''}</span>
      {bill.void && <span className="text-[11px] px-1.5 py-0.5 rounded bg-black/[0.06] dark:bg-white/[0.1]">已作废</span>}
      <span className="ml-auto flex items-center gap-1 text-xs">
        {!bill.void && <>
          <button type="button" className="text-primary px-1.5 py-1"
            onClick={() => setSupplementing(!supplementing)}>补充</button>
          <button type="button" className="text-muted-foreground px-1.5 py-1"
            onClick={startEdit}>修改</button>
          <button type="button" className="text-muted-foreground px-1.5 py-1"
            onClick={() => window.confirm('作废这张账？作废后不计入总账单，不能再修改。')
              && void run('void-' + bill.id, 'bookkeeping_void_bill', {id: bill.id})}>作废</button>
        </>}
        <button type="button" className="text-muted-foreground px-1.5 py-1"
          onClick={() => void exportAndOpen({bill_id: bill.id, format: 'html'})}>导出</button>
      </span>
    </div>
    {bill.dup_suppressed && <div className="flex flex-wrap items-center gap-2 mb-2
        text-xs px-2.5 py-2 rounded-lg bg-[#fff8e1] text-[#8a6d00]
        dark:bg-[#8a6d00]/20 dark:text-[#ffd54f]">
      <span>⚠ 与该联系人另一笔账完全相同，已只记一笔，这笔不计入总账。</span>
      <button type="button" className="font-medium underline"
        onClick={() => void run('dup-' + bill.id,
          'bookkeeping_restore_duplicate', {id: bill.id})}>
        恢复成 2 笔</button>
    </div>}
    {bill.role === 'supplier' && <div className={
      'text-sm mb-3 rounded-lg px-3 py-2 ' + (bill.match_status === 'matched'
        ? 'bg-green-500/10 text-green-700 dark:text-green-400'
        : 'bg-amber-500/10 text-amber-700 dark:text-amber-400')}>
      {bill.match_status === 'matched'
        ? <>对应客户 {bill.matched_customer_display} · {bill.matched_customer_time}（修改会同步客户原单）</>
        : bill.match_reason || '等待核对客户原单'}
    </div>}
    {bill.role === 'supplier' && !bill.void && !bill.dup_suppressed
        && bill.match_status !== 'matched' && <div className="mb-3 space-y-2">
      {suggested && <div className="text-sm rounded-lg bg-primary/5 p-3 space-y-2">
        <p className="font-medium">AI 建议匹配 {suggested.display} · {suggested.time}</p>
        <p>{suggested.reason}</p>
        {suggested.checks && <p className="text-xs text-muted-foreground">
          多项核对：{Object.entries(suggested.checks).map(([key, value]) =>
            `${({numbers: '号码/重复', play: '玩法', unit_amount: '每注金额',
              total_amount: '总额', repetitions: '重复次数', time: '时间'} as any)[key] || key} ${value}`
          ).join(' · ')}
        </p>}
        <p className="whitespace-pre-wrap break-words text-muted-foreground">
          {suggested.original}
        </p>
        {suggested.source_kind === 'image' && suggested.session
            && suggested.source_message_ids?.[0] && (() => {
          const [shard, localId, serverId] = String(suggested.source_message_ids[0]).split(':')
          return <LocalMediaPreview hint={{scope: suggested.scope, session: suggested.session,
            shard: Number(shard), local_id: Number(localId), server_id: serverId, kind: 'image'}}/>
        })()}
        <Button size="sm" disabled={!!busy} onClick={() =>
          void run('match-' + bill.id, 'bookkeeping_match_forward', {
            id: bill.id, customer_bill_id: suggested.customer_bill_id,
          })}>确认匹配</Button>
      </div>}
      <Button size="sm" variant="outline" disabled={!!busy} onClick={async () => {
        const result = await run('ai-match-' + bill.id, 'bookkeeping_ai_match_forwards', {id: bill.id})
        if (result && !result.ai_suggested) toast.info('AI 未找到足够明确的客户原单')
      }}>{busy === 'ai-match-' + bill.id ? 'AI 正在比对…' : 'AI 匹配客户原单'}</Button>
    </div>}
    {bill.source_text && <p className="text-xs text-muted-foreground mb-2 truncate">
      原消息：{bill.source_text}</p>}
    {!!bill.items.length && <div className="text-xs text-muted-foreground">
      {row('产品', '计算', '金额')}</div>}
    {bill.items.map((item: any) => {
      const problem = !!item.problem
      const marked = item.special_match
      const cls = problem
        ? 'bg-[#fff1f1] text-[#fa5151] dark:bg-[#fa5151]/10'
        : marked ? 'bg-[#e7f8ef] text-[#046c4e] dark:bg-[#046c4e]/15 dark:text-emerald-300' : ''
      const expandable = (item.includes || []).length > 0
      return <div key={item.id}>
        <div onClick={() => expandable && setExpanded(!expanded)}
          className={expandable ? 'cursor-pointer' : ''}>
          {row(item.name + (item.settlement_label ? ' · ' + item.settlement_label : '')
              + (expandable ? (expanded ? ' ▾' : ' ▸') : ''),
            item.plain_calc,
            item.plain_amount,
            cls, item.unit_price !== undefined && item.unit_price !== null)}
        </div>
        {!plain && (item.unique_adjustments || []).map((adj: any, adjIndex: number) =>
          <div key={'adj-' + adjIndex}
            className="flex items-baseline justify-between gap-x-5 px-1.5 py-1 pl-5 rounded bg-[#e7f8ef] text-[#046c4e] dark:bg-[#046c4e]/15 dark:text-emerald-300">
            <span>{adj.product} {adj.text}</span>
            <span className="text-right">{money(adj.delta, symbol)}</span>
          </div>)}
        {expandable && expanded && item.includes.map((inc: any) =>
          <div key={inc.product_id + inc.name}>
            {row(inc.name + (inc.settlement_label ? ' · ' + inc.settlement_label : ''),
              '—',
              inc.plain_amount,
              (inc.special_match || (!plain && inc.special))
                ? 'bg-[#e7f8ef] text-[#046c4e] dark:bg-[#046c4e]/15 dark:text-emerald-300'
                : 'text-muted-foreground',
              false, true)}
          </div>)}
        {problem && <p className="text-xs text-[#fa5151] px-1.5 py-0.5">
          「{item.name}」{item.problem}</p>}
      </div>
    })}
    <div className="border-t border-black/[0.05] dark:border-white/[0.07] mt-1.5 pt-1">
      {row('总数', '', plain ? bill.plain_total : bill.total, '', true)}
    </div>
    {(bill.issues || []).map((issue: any, index: number) =>
      <p key={index} className="text-xs text-[#fa5151] px-1.5 py-0.5">{issue.reason}</p>)}
    {(bill.supplements || []).map((supp: string, index: number) =>
      <p key={index} className="text-xs text-[#d97c06] px-1.5 py-0.5">补充：{supp}</p>)}
    {bill.recognition_note &&
      <p className="text-xs text-[#7b1fa2] px-1.5 py-0.5">{bill.recognition_note}</p>}
    {supplementing && <div className="mt-3 space-y-2">
      <p className="text-xs text-muted-foreground">
        补充后会把原消息和补充说明一起再发给 AI，重新出一张账（原账单被新账替换，失败则保留原账）。</p>
      <textarea className="w-full rounded-lg border border-black/[0.08] dark:border-white/[0.1] bg-transparent p-2 text-sm"
        rows={3} value={suppText} onChange={e => setSuppText(e.target.value)}
        placeholder="如：刚才那个是澳门的；马的价格改成30；再加一个羊20"/>
      <div className="flex gap-2">
        <Button size="sm" disabled={busy === 'supp-' + bill.id} onClick={() => void supplement()}>
          {busy === 'supp-' + bill.id ? '重新出账中…' : '重新出账'}</Button>
        <Button size="sm" variant="ghost" onClick={() => setSupplementing(false)}>取消</Button>
      </div>
    </div>}
    {editing && <div className="mt-3 space-y-2">
      <div className="flex items-center gap-2 text-sm">
        <span>地区</span>
        {(['hk', 'mo'] as const).map(region =>
          <Button key={region} size="sm" variant={draftRegion === region ? 'default' : 'outline'}
            onClick={() => setDraftRegion(region)}>{REGION_LABEL[region]}</Button>)}
        {!bill.region && <span className="text-xs text-[#fa5151]">未标记，点选补上</span>}
      </div>
      {draft.map((line, index) => <div key={index} className="flex items-center gap-2">
        <Input className="flex-1 h-8" list="bk-products" value={line.name}
          placeholder="产品名" onChange={e => setDraft(draft.map((d, i) =>
            i === index ? {...d, name: e.target.value} : d))}/>
        <span className="text-sm">¥</span>
        <Input className="w-24 h-8 text-right" type="number" value={line.amount}
          placeholder="价格" onChange={e => setDraft(draft.map((d, i) =>
            i === index ? {...d, amount: e.target.value} : d))}/>
        <button type="button" className="text-xs text-[#fa5151] px-1"
          onClick={() => setDraft(draft.filter((_, i) => i !== index))}>删除该条</button>
      </div>)}
      <datalist id="bk-products">
        {products.map((p: any) => <option key={p.id} value={p.name}/>)}
      </datalist>
      <button type="button" className="text-sm text-primary"
        onClick={() => setDraft([...draft, {name: '', amount: ''}])}>＋ 添加产品</button>
      <div className="flex gap-2">
        <Button size="sm" disabled={busy === 'edit-' + bill.id} onClick={() => void saveEdit()}>保存修改</Button>
        <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>取消</Button>
      </div>
    </div>}
  </section>
}

function ContactDetail({contact, bills, data, scope, onBack, run, busy, analyze, remove}:
  {contact: any, bills: any[], data: any, scope: any, onBack: () => void,
   run: any, busy: string,
   analyze: (c: any, start?: string, end?: string, region?: string, full?: boolean, messageId?: string) => Promise<any>,
   remove: (c: any) => void}) {
  const symbol = data?.settings?.currency_symbol || '¥'
  const [messages, setMessages] = useState<any[]>([])
  const [cursor, setCursor] = useState<any>(null)
  const [more, setMore] = useState(false)
  const [loading, setLoading] = useState(false)
  const [onlyBills, setOnlyBills] = useState(false)
  const [region, setRegion] = useState(data?.settings?.last_region || 'mo')
  const role = contact.role as BkRole
  const day = data?.settings?.bookkeeping_date
  const dayTotal = bills.filter((b: any) =>
    b.date === day && !b.void && b.role === role)
    .reduce((sum: number, b: any) => sum + (b.plain_total ?? b.total), 0)
  const billsByMsg = useMemo(() => {
    const map: Record<string, any[]> = {}
    for (const bill of bills)
      for (const sid of bill.source_message_ids || [])
        (map[sid] ||= []).push(bill)
    return map
  }, [bills])
  const loadPage = useCallback(async (before?: any) => {
    setLoading(true)
    try {
      // Only the bookkeeping day's messages load here.
      const page = await call('messages',
        {session: contact.session, scope, start: day, end: day, limit: 500,
         ...(before ? {before} : {})})
      setMessages(prev => before ? [...page.messages, ...prev] : page.messages)
      setCursor(page.cursor)
      setMore(!!page.more)
      return page
    } catch (e) { report(e); return null } finally { setLoading(false) }
  }, [contact.session, scope, day])
  useEffect(() => { void loadPage() }, [loadPage])
  const shown = onlyBills ? messages.filter((m: any) => billsByMsg[msgId(m)]) : messages
  return <div>
    <div className="flex flex-wrap items-center gap-2 mb-4">
      <Button size="sm" variant="ghost" onClick={onBack}><ArrowLeft/>返回</Button>
      <BkAvatar name={contact.display} url={contact.avatar_url} className="w-9 h-9"/>
      <div className="min-w-0">
        <div className="font-semibold truncate">{contact.display}</div>
        <div className="text-xs text-muted-foreground">
          {ROLE_LABEL[role]} · {STATUS_LABEL[recognitionStatus(contact, data?.analyze_progress)]}
          {contact.recognition_error ? `（${contact.recognition_error}）` : ''}
          {' '}· 上次识别 {dateTime(contact.last_analyzed_at)} ·
          {' '}{day} 当日 {money(dayTotal, symbol)}
        </div>
      </div>
      <span className="ml-auto flex flex-wrap items-center gap-2">
        <span className="flex items-center gap-1 text-xs text-muted-foreground">本笔地区
          {(['hk', 'mo'] as const).map(value =>
            <Button key={value} size="sm" variant={region === value ? 'default' : 'outline'}
              onClick={() => setRegion(value)}>{REGION_LABEL[value]}</Button>)}
        </span>
        <Button size="sm" disabled={busy === 'analyze-' + contact.id
            || !!runningJobFor(data, contact.id)}
          onClick={() => void analyze(contact, day, day, region)}>
          <Bot/>{busy === 'analyze-' + contact.id || runningJobFor(data, contact.id)
            ? (data?.analyze_progress?.[contact.id]
              ? `识别中 ${data.analyze_progress[contact.id].done}/${data.analyze_progress[contact.id].total} 批`
              : '识别中…')
            : contact.last_recognized_message_id ? '重新识别' : 'AI 识别'}</Button>
        {!!contact.last_recognized_message_id &&
          <Button size="sm" variant="outline" disabled={busy === 'analyze-' + contact.id
              || !!runningJobFor(data, contact.id)}
            onClick={() => void analyze(contact, undefined, undefined, region, true)}>
            重新识别全部</Button>}
        <Button size="sm" variant="ghost" onClick={() => remove(contact)}><UserMinus/>移除</Button>
      </span>
    </div>
    <p className="text-xs text-muted-foreground mb-3">
      {role === 'supplier'
        ? '逐条核查我转发的文字和图片，匹配客户原单后沿用客户账明细。未匹配和归属不明的消息会显示提醒。'
        : '客户按对方发送的消息记账。只显示和识别记账日期当天的消息；点识别先清掉当天旧账，再全量识别当天全部记录和图片（每批10条并发），每条消息独立出账。默认澳门地区，消息上下文提到地区时按上下文识别。'}
      点识别/重新识别第一步先清掉旧的已识别账单（包括手动纠正/确认过的），再重新出账，这样不会乱。
    </p>
    <section className="settings-card !py-4">
      <div className="flex items-center gap-2 mb-3">
        <h3 className="font-semibold text-sm">聊天记录</h3>
        <label className="ml-auto flex items-center gap-1.5 text-xs text-muted-foreground cursor-pointer">
          <input type="checkbox" checked={onlyBills} onChange={e => setOnlyBills(e.target.checked)}/>
          只看账单消息</label>
      </div>
      {more && !onlyBills && <div className="text-center mb-3">
        <Button size="sm" variant="ghost" disabled={loading} onClick={() => void loadPage(cursor)}>
          {loading ? '加载中…' : '加载更早消息'}</Button></div>}
      <div className="space-y-3">
        {shown.map((m: any) => {
          const id = msgId(m), mine = !!m.is_sender
          const msgBills = billsByMsg[id] || []
          return <div key={id} className={`flex flex-col ${mine ? 'items-end' : 'items-start'}`}>
            <div className="text-[11px] text-muted-foreground mb-0.5 flex items-center gap-2">
              <span>{mine ? '我' : (m.sender || contact.display)} · {m.time_str || ''}</span>
              {(role === 'supplier' ? mine : !mine)
                && (m.kind === 'image' || (m.text || '').trim()) && <>
                {!msgBills.length
                  && (contact.no_bill_message_ids || []).includes(id) &&
                  <span className="px-1.5 py-0.5 rounded bg-black/[0.05] dark:bg-white/[0.08]">已确认无账</span>}
                <button type="button" className="text-primary"
                  disabled={busy === 'analyze-msg-' + id
                    || !!runningJobFor(data, contact.id)}
                  onClick={() => void analyze(contact, day, day, region, false, id)}>
                  {busy === 'analyze-msg-' + id ? '识别中…' : '重新识别这一条'}</button>
              </>}
            </div>
            <div className={`max-w-[78%] rounded-2xl px-3.5 py-2 text-sm whitespace-pre-wrap break-words ${
              mine ? 'bg-primary/15 rounded-br-md' : 'bg-black/[0.05] dark:bg-white/[0.07] rounded-bl-md'}`}>
              {m.kind === 'image'
                ? <LocalMediaPreview hint={{scope, session: contact.session,
                    shard: m.shard, local_id: m.local_id,
                    server_id: String(m.server_id), kind: 'image'}}/>
                : (m.text || `[${m.type_name || m.kind || '消息'}]`)}
            </div>
            {msgBills.map((bill: any) => <div key={bill.id} className="mt-2 w-full max-w-xl">
              <BillCard bill={bill} symbol={symbol} run={run} busy={busy} plain
                products={data?.products || []}/>
            </div>)}
          </div>
        })}
        {!shown.length && <p className="text-sm text-muted-foreground text-center py-8">
          {loading ? '加载聊天记录…' : onlyBills ? '暂无账单消息，先点「AI 识别全部」。' : '暂无聊天记录。'}</p>}
      </div>
    </section>
  </div>
}

export function ContactsPage({role, sessions, library, onConnect}:
  {role: BkRole, sessions: any[], library: any, onConnect: () => void}) {
  const {data, busy, run} = useBookkeeping()
  const [query, setQuery] = useState('')
  const [addOpen, setAddOpen] = useState(false)
  const [addQuery, setAddQuery] = useState('')
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [detailId, setDetailId] = useState('')
  const [ownSessions, setOwnSessions] = useState<any[]>([])
  useEffect(() => {
    if (library && !sessions.length)
      call('sessions').then(setOwnSessions).catch(report)
  }, [library, sessions.length])
  const allSessions = sessions.length ? sessions : ownSessions
  const sessionById = useMemo(() =>
    Object.fromEntries(allSessions.map((s: any) => [s.username, s])), [allSessions])
  const contacts = (data?.contacts || []).filter((c: any) => c.role === role)
  const bills = (data?.bills || []).filter((b: any) => b.role === role)
  const symbol = data?.settings?.currency_symbol || '¥'
  const day = data?.settings?.bookkeeping_date
  const label = ROLE_LABEL[role]
  const contactSessions = new Set(contacts.map((c: any) => c.session))
  const candidates = useMemo(() => allSessions
    .filter((s: any) => !contactSessions.has(s.username))
    .filter((s: any) => !addQuery || (s.display || '').toLowerCase().includes(addQuery.toLowerCase())
      || (s.username || '').toLowerCase().includes(addQuery.toLowerCase()))
    .slice(0, 100), [allSessions, addQuery, data])
  const shownContacts = contacts.filter((c: any) =>
    !query || (c.display || '').toLowerCase().includes(query.toLowerCase()))
  const detail = contacts.find((c: any) => c.id === detailId)

  const analyze = async (contact: any, start?: string, end?: string, region?: string, full?: boolean, messageId?: string) => {
    // Background job: returns immediately, recognition keeps
    // running on the backend when switching menus; the watcher
    // toasts completion and refreshes this page if still mounted.
    const result = await run(
      messageId ? 'analyze-msg-' + messageId : 'analyze-' + contact.id,
      messageId ? 'bookkeeping_analyze_message' : 'bookkeeping_analyze',
      {contact_id: contact.id, start, end, region, full: !!full,
       message_id: messageId})
    if (!result) return null
    toast.info(result.already_running
      ? `${contact.display} 正在识别中…`
      : `已在后台识别：${contact.display}，可切换菜单`)
    return result
  }
  const analyzeAll = async () => {
    const result = await run('analyze-all', 'bookkeeping_analyze_all', {role})
    if (!result) return
    toast.info(result.already_running
      ? '正在识别中…'
      : `已在后台批量识别 ${contacts.length} 个${label}会话，可切换菜单`)
  }
  const addPicked = async () => {
    for (const username of picked) {
      const session = sessionById[username]
      await run('add', 'bookkeeping_add_contact',
        {role, session: username, display: session?.display, avatar_url: session?.avatar_url})
    }
    setPicked(new Set()); setAddOpen(false)
    toast.success(`已加入${label}列表`)
  }
  const remove = (contact: any) => {
    if (window.confirm(`把 ${contact.display} 移出${label}列表？已生成的账单会保留。`)) {
      void run('remove', 'bookkeeping_remove_contact', {id: contact.id})
      setDetailId('')
    }
  }

  if (detail) return <div className="page-shell">
    <ContactDetail contact={detail} data={data} scope={data?.scope}
      bills={bills.filter((b: any) => b.contact_id === detail.id)}
      onBack={() => setDetailId('')} run={run} busy={busy}
      analyze={analyze} remove={remove}/>
  </div>

  return <div className="page-shell">
    <div className="flex items-center gap-2 mb-1">
      <h2 className="text-lg font-semibold">{label}</h2>
      <span className="text-sm text-muted-foreground">{contacts.length} 个会话 · {day}</span>
      <span className="ml-auto flex items-center gap-2">
        <Button size="sm" variant="outline"
          disabled={!contacts.length || busy === 'analyze-all'
            || contacts.some((c: any) => runningJobFor(data, c.id))}
          onClick={() => void analyzeAll()}>
          <Sparkles/>{contacts.some((c: any) => runningJobFor(data, c.id))
            ? '识别中…' : '批量全部识别'}</Button>
        <Button size="sm" aria-label={`添加${label}`} title={`添加${label}`}
          onClick={() => setAddOpen(true)}><Plus/></Button>
      </span>
    </div>
    <p className="text-xs text-muted-foreground mb-3">
      点会话查看聊天记录和对应账单；右上角 + 添加会话，「批量全部识别」默认只识别各会话上次识别之后的新消息，每批10条并发（含图片）。
      列表金额为记账日期当日合计。 <DateSwitcher day={day} run={run}/>
      {data?.settings?.analysis_mode === 'local'
        ? '当前为本地规则识别（离线，仅简写报价清单）。'
        : '识别时聊天文本与图片会发送到「设置」中配置的 AI 接口。'}
    </p>
    {!library && <section className="settings-card mb-4 !py-4">
      <p className="text-sm text-muted-foreground mb-3">
        尚未连接微信。连接后才能添加{label}会话；微信数据目录留空自动检测</p>
      <Button size="sm" onClick={onConnect}>连接微信</Button></section>}
    <div className="relative mb-2 max-w-sm">
      <Search className="w-4 h-4 absolute left-3 top-2.5 text-muted-foreground"/>
      <Input className="pl-9 h-9" placeholder={`搜索${label}`} value={query}
        onChange={e => setQuery(e.target.value)}/></div>
    <div className="space-y-0.5">
      {shownContacts.map((contact: any) => {
        const mine = bills.filter((b: any) => b.contact_id === contact.id
          && b.role === contact.role && b.date === day && !b.void)
        const total = mine.reduce((sum: number, b: any) => sum + (b.plain_total ?? b.total), 0)
        const allMine = bills.filter((b: any) => b.contact_id === contact.id
          && b.role === contact.role && !b.void)
        const latestDay = allMine.length
          ? allMine.map((b: any) => b.date).sort().at(-1) : ''
        const latestTotal = allMine.filter((b: any) => b.date === latestDay)
          .reduce((sum: number, b: any) => sum + (b.plain_total ?? b.total), 0)
        const problems = mine.reduce((sum: number, b: any) => sum + (b.problems || 0), 0)
        const status = recognitionStatus(contact, data?.analyze_progress)
        const session = sessionById[contact.session]
        return <div key={contact.id} role="button" tabIndex={0}
          className="group flex items-center gap-3 px-3 py-2.5 rounded-xl cursor-pointer hover:bg-black/[0.04] dark:hover:bg-white/[0.04]"
          onClick={() => setDetailId(contact.id)}
          onKeyDown={e => e.key === 'Enter' && setDetailId(contact.id)}>
          <BkAvatar name={contact.display}
            url={session?.avatar_url || contact.avatar_url}/>
          <span className="min-w-0 flex-1">
            <span className="flex items-center gap-2">
              <span className="text-sm font-medium truncate">{contact.display}</span>
              {session?.is_group && <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-muted text-muted-foreground">群聊</span>}
              <span className={`text-[10px] px-1.5 py-0.5 rounded-full ${
                status === 'recognized'
                  ? 'bg-green-500/10 text-green-700 dark:text-green-400'
                  : status === 'recognizing'
                    ? 'bg-amber-500/10 text-amber-700 dark:text-amber-400'
                    : 'bg-black/[0.06] text-muted-foreground dark:bg-white/[0.1]'}`}>
                {STATUS_LABEL[status]}</span>
              {problems > 0 && <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-[#fa5151] text-white">{problems} 处待核对</span>}
            </span>
            <span className="block text-xs text-muted-foreground truncate">
              {status === 'unrecognized'
                ? '未识别，点击进入查看聊天记录'
                : session?.summary || (contact.last_analyzed_at
                  ? `上次识别 ${dateTime(contact.last_analyzed_at)}` : '尚未识别，点击进入查看聊天记录')}
            </span>
          </span>
          <span className="text-right shrink-0">
            <span className="block text-sm font-medium">
              {status === 'unrecognized' ? '未识别'
                : status === 'recognizing' ? '识别中…'
                : mine.length ? money(total, symbol)
                : latestDay ? money(latestTotal, symbol) : '暂无账单'}</span>
            <span className="block text-xs text-muted-foreground">
              {status !== 'recognized' ? STATUS_LABEL[status]
                : mine.length ? `${mine.length} 张账单`
                : latestDay ? `${latestDay} 的账` : ''}</span>
          </span>
          <button type="button" aria-label="单独识别" title="单独识别（先清当天旧账）"
            className="opacity-0 group-hover:opacity-100 p-1.5 rounded-full hover:bg-black/[0.06] dark:hover:bg-white/[0.08]"
            disabled={busy === 'analyze-' + contact.id
              || !!runningJobFor(data, contact.id)}
            onClick={e => {e.stopPropagation(); void analyze(contact)}}>
            <Bot className="w-4 h-4"/></button>
          <ChevronRight className="w-4 h-4 text-muted-foreground shrink-0"/>
        </div>
      })}
      {!shownContacts.length && <div className="py-14 text-center">
        <p className="text-sm text-muted-foreground mb-3">暂无{label}会话</p>
        <Button size="sm" onClick={() => setAddOpen(true)}><Plus/>添加{label}</Button></div>}
    </div>
    <Dialog open={addOpen} onOpenChange={setAddOpen}>
      <DialogContent className="flex max-h-[calc(100vh-2rem)] w-[calc(100%_-_2rem)] max-w-md flex-col gap-3 p-5">
        <DialogTitle>添加{label}</DialogTitle>
        <div className="relative">
          <Search className="w-4 h-4 absolute left-3 top-2.5 text-muted-foreground"/>
          <Input className="pl-9" placeholder="搜索好友 / 群聊" value={addQuery}
            onChange={e => setAddQuery(e.target.value)}/></div>
        <div className="max-h-80 overflow-y-auto space-y-0.5">
          {candidates.map((s: any) => <label key={s.username}
            className="flex items-center gap-2.5 px-2 py-1.5 rounded-lg hover:bg-black/[0.04] dark:hover:bg-white/[0.04] cursor-pointer">
            <input type="checkbox" checked={picked.has(s.username)} onChange={e => {
              const next = new Set(picked)
              if (e.target.checked) next.add(s.username); else next.delete(s.username)
              setPicked(next)
            }}/>
            <BkAvatar name={s.display} url={s.avatar_url} className="w-8 h-8"/>
            <span className="min-w-0 flex-1">
              <span className="block text-sm truncate">{s.display}</span>
              <span className="block text-xs text-muted-foreground truncate">{s.summary || ''}</span>
            </span>
            <span className="text-xs text-muted-foreground">{s.is_group ? '群聊' : '好友'}</span>
          </label>)}
          {!candidates.length && <p className="text-sm text-muted-foreground py-6 text-center">
            {library ? '没有可添加的会话（可能都已加入，或会话尚未加载）。' : '请先连接微信。'}</p>}
        </div>
        <div className="flex justify-end gap-2">
          <Button size="sm" variant="ghost" onClick={() => setAddOpen(false)}>取消</Button>
          <Button size="sm" disabled={!picked.size || busy === 'add'} onClick={() => void addPicked()}>
            加入{label}（{picked.size}）</Button>
        </div>
      </DialogContent>
    </Dialog>
  </div>
}


const bkMdComponents = {
  table: ({children}: any) =>
    <div className="overflow-x-auto my-2 rounded-lg border border-black/[0.06] dark:border-white/[0.08]">
      <table className="w-full text-[13px] border-collapse">{children}</table></div>,
  th: ({children}: any) =>
    <th className="px-2.5 py-1.5 text-left font-semibold bg-black/[0.04] dark:bg-white/[0.06] border-b border-black/[0.06] dark:border-white/[0.08]">{children}</th>,
  td: ({children}: any) =>
    <td className="px-2.5 py-1.5 border-b border-black/[0.04] dark:border-white/[0.05]">{children}</td>,
  h1: ({children}: any) => <h1 className="text-base font-bold mt-3 mb-1.5">{children}</h1>,
  h2: ({children}: any) => <h2 className="text-[15px] font-bold mt-3 mb-1.5">{children}</h2>,
  h3: ({children}: any) => <h3 className="text-sm font-semibold mt-2.5 mb-1">{children}</h3>,
  p: ({children}: any) => <p className="my-1.5 leading-relaxed">{children}</p>,
  ul: ({children}: any) => <ul className="list-disc pl-5 my-1.5 space-y-0.5">{children}</ul>,
  ol: ({children}: any) => <ol className="list-decimal pl-5 my-1.5 space-y-0.5">{children}</ol>,
  code: ({children}: any) =>
    <code className="px-1 py-0.5 rounded bg-black/[0.06] dark:bg-white/[0.1] text-[12px]">{children}</code>,
}

function BkMarkdown({body}: {body: string}) {
  return <div className="text-sm break-words">
    <ReactMarkdown skipHtml remarkPlugins={[remarkGfm]} components={bkMdComponents}>
      {body}</ReactMarkdown>
  </div>
}

/** Streaming AI chat: backend streams, frontend polls increments. */
function useAiStream(kind: 'chat' | 'chat_all') {
  const [messages, setMessages] = useState<any[]>([])
  const [streaming, setStreaming] = useState(false)
  const send = async (text: string, base = messages) => {
    const content = text.trim()
    if (!content || streaming) return
    const next = [...base, {role: 'user', content}, {role: 'assistant', content: ''}]
    setMessages(next)
    setStreaming(true)
    try {
      const {stream_id} = await call('bookkeeping_ai_stream_start',
        {kind, messages: next.slice(0, -1)})
      let offset = 0, acc = ''
      for (;;) {
        await new Promise(resolve => setTimeout(resolve, 120))
        const poll = await call('bookkeeping_ai_stream_poll',
          {stream_id, offset})
        if (poll.text) {
          acc += poll.text
          offset = poll.length
          setMessages([...next.slice(0, -1), {role: 'assistant', content: acc}])
        }
        if (poll.done) {
          if (poll.error) throw new Error(poll.error)
          break
        }
      }
      if (!acc)
        setMessages([...next.slice(0, -1),
          {role: 'assistant', content: '（AI 没有返回内容）'}])
    } catch (e) {
      report(e)
      setMessages(next.slice(0, -1))
    } finally { setStreaming(false) }
  }
  return {messages, setMessages, streaming, send}
}

function AiMessageList({messages, streaming, hideFirst = ''}:
  {messages: any[], streaming: boolean, hideFirst?: string}) {
  const boxRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    boxRef.current?.scrollTo({top: boxRef.current.scrollHeight})
  }, [messages])
  const shown = messages.filter(m => !(m.role === 'user' && m.content === hideFirst))
  return <div ref={boxRef} className="space-y-3 overflow-y-auto pr-1">
    {shown.map((message, index) =>
      <div key={index} className={`flex gap-2.5 ${message.role === 'user' ? 'justify-end' : 'justify-start'}`}>
        {message.role === 'assistant' &&
          <span className="w-7 h-7 rounded-full bg-primary/12 text-primary grid place-items-center shrink-0 mt-0.5">
            <Bot className="w-4 h-4"/></span>}
        <div className={`max-w-[86%] rounded-2xl px-3.5 py-2 ${
          message.role === 'user'
            ? 'bg-primary text-primary-foreground rounded-br-md text-sm whitespace-pre-wrap break-words'
            : 'bg-black/[0.04] dark:bg-white/[0.06] rounded-bl-md'}`}>
          {message.role === 'assistant'
            ? (message.content
                ? <BkMarkdown body={message.content}/>
                : <span className="text-sm text-muted-foreground">AI 思考中…</span>)
            : message.content}
          {streaming && message.role === 'assistant' && index === shown.length - 1 &&
            !!message.content && <span className="animate-pulse">▍</span>}
        </div>
      </div>)}
  </div>
}

const ANALYZE_PROMPT = '请做对账分析：先分地区（香港、澳门）看客户总数和供应商总数是否对平、差值多少。' +
  '如果对不上，逐项定位差异：哪个产品、哪边多或少、数量差和金额差各多少，' +
  '并结合明细指出最可能是哪个客户/供应商的哪一笔账没对上（写明联系人、第几笔、产品和金额），' +
  '按可能性排序，给出该去核对什么。普通合计和最终结算两种口径都看一下，说明差异出在哪种口径。' +
  '如果全部对平，直接说对平并给各地区总数。'

export function AiAnalyzeDialog({data}: {data: any, run?: any, busy?: string}) {
  const [open, setOpen] = useState(false)
  const {messages, setMessages, streaming, send} = useAiStream('chat')
  const [input, setInput] = useState('')
  return <>
    <Button size="sm" variant="outline" onClick={() => {
      setOpen(true)
      if (!messages.length) void send(ANALYZE_PROMPT, [])
    }}><Bot/>AI分析</Button>
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="max-w-3xl">
        <DialogTitle className="flex items-center gap-2">
          <span className="w-8 h-8 rounded-full bg-primary/12 text-primary grid place-items-center">
            <Bot className="w-4.5 h-4.5"/></span>
          AI 对账分析</DialogTitle>
        <p className="text-xs text-muted-foreground -mt-1">
          {data?.settings?.bookkeeping_date} 的账 · 客户与供应商对不上时，定位到哪个客户哪一笔</p>
        <div className="my-2 h-[55vh] flex flex-col rounded-xl bg-black/[0.02] dark:bg-white/[0.03] p-3">
          <AiMessageList messages={messages} streaming={streaming}
            hideFirst={ANALYZE_PROMPT}/>
        </div>
        <div className="flex gap-2">
          <Input className="flex-1" placeholder="继续追问，如 第二笔再看看" value={input}
            onChange={e => setInput(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter') { void send(input); setInput('') } }}/>
          <Button size="sm" variant="outline" disabled={streaming}
            onClick={() => { setMessages([]); void send(ANALYZE_PROMPT, []) }}>重新分析</Button>
          <Button size="sm" disabled={streaming}
            onClick={() => { void send(input); setInput('') }}>发送</Button>
        </div>
      </DialogContent>
    </Dialog>
  </>
}

export function AiChatPage() {
  const {messages, setMessages, streaming, send} = useAiStream('chat_all')
  const [input, setInput] = useState('')
  const presets = [
    ['对账分析', ANALYZE_PROMPT],
    ['分析全部账单', '请结合全部聊天记录和全部账单分析：各客户/供应商的账目情况、地区分布、异常（价格不一致、重复、同客户同产品多次）、待核对项，并给建议。'],
  ]
  return <div className="page-shell">
    <header className="page-heading"><h2>AI 聊天</h2>
      <p className="text-sm text-muted-foreground mt-1">
        上下文包含全部客户/供应商聊天记录和全部账单，可以通过聊天分析账单、对账找差异。
        发送时会把这些内容发给设置中配置的 AI 接口。</p></header>
    <section className="settings-card !py-4">
      <div className="flex flex-wrap items-center gap-2 mb-1">
        <span className="ml-auto flex gap-2">
          {presets.map(([label, prompt]) =>
            <Button key={label} size="sm" variant="outline" disabled={streaming}
              onClick={() => void send(prompt)}>{label}</Button>)}
          {!!messages.length && <Button size="sm" variant="ghost"
            onClick={() => setMessages([])}>清空对话</Button>}
        </span>
      </div>
      {!messages.length && <p className="text-sm text-muted-foreground my-3">
        可以问：今天哪一笔对不上？某客户一共买了多少？哪个产品价格不一致？</p>}
      <div className="my-3 min-h-64 max-h-[60vh] flex flex-col">
        <AiMessageList messages={messages} streaming={streaming}/>
      </div>
      <div className="flex gap-2">
        <Input className="flex-1" placeholder="问 AI，如 今天哪一笔对不上？" value={input}
          onChange={e => setInput(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') { void send(input); setInput('') } }}/>
        <Button size="sm" disabled={streaming}
          onClick={() => { void send(input); setInput('') }}>发送</Button>
      </div>
    </section>
  </div>
}


/** Ledger groups for one side. 补差（认可）账挂在原联系人 id 上但角色
 * 在对面，必须单独成组，否则会算进原边、总账差值抹不平。 */
function ledgerGroups(data: any, bills: any[], role: BkRole) {
  const contacts = data?.contacts || []
  const groups = contacts.filter((c: any) => c.role === role)
    .map((contact: any) => ({id: contact.id, display: contact.display,
      avatar_url: contact.avatar_url,
      bills: bills.filter((b: any) =>
        b.contact_id === contact.id && b.role === role)}))
  const adjIds = [...new Set(bills
    .filter((b: any) => b.role === role && b.source_kind === 'adjustment')
    .map((b: any) => b.contact_id))]
  for (const cid of adjIds) {
    const origin = contacts.find((c: any) => c.id === cid)
    groups.push({id: 'adjustment-' + cid,
      display: '补差（认可）' + (origin ? '·' + origin.display : ''),
      avatar_url: origin?.avatar_url,
      bills: bills.filter((b: any) => b.contact_id === cid
        && b.role === role && b.source_kind === 'adjustment')})
  }
  return groups.filter((g: any) => g.bills.length)
}

function LedgerTable({data, bills, symbol, mode = 'plain'}:
  {data: any, bills: any[], symbol: string, mode?: 'plain' | 'final'}) {
  // Front is always the plain originals (identical to 总账单);
  // settlement appends purple 特价/平价 rows after, and the
  // settlement total sits in the header total row, not the bottom.
  const columns = (role: BkRole) => ledgerGroups(data, bills, role)
    .map((group: any) => ({
      contact: group,
      amounts: group.bills.map((b: any) => b.plain_total ?? b.total),
      adjustments: group.bills.flatMap((b: any) => b.unique_adjustments || []),
      plain: group.bills.reduce((sum: number, b: any) =>
        sum + (b.plain_total ?? b.total), 0),
      settlement: group.bills.reduce((sum: number, b: any) => sum + b.total, 0),
    }))
  const customers = columns('customer'), suppliers = columns('supplier')
  const rows = Math.max(0, ...[...customers, ...suppliers]
    .map((col: any) => col.amounts.length))
  const totalOf = (cols: any[]) =>
    cols.reduce((sum, col) => sum + col.amounts.reduce((a: number, b: number) => a + b, 0), 0)
  const adjRows = Math.max(0, ...[...customers, ...suppliers]
    .map((col: any) => col.adjustments.length))
  const uniqueCell = 'px-3 py-2 text-right tabular-nums border-b border-r border-black/[0.06] dark:border-white/[0.07] whitespace-normal break-all text-[13px] font-semibold text-[#7b1fa2] dark:text-purple-300 bg-[#faf5ff] dark:bg-purple-950/30'
  const cell = 'px-3 py-2 text-right tabular-nums border-b border-r border-black/[0.06] dark:border-white/[0.07] whitespace-nowrap'
  const head = 'px-2 py-2.5 text-center font-semibold break-words border-b-2 border-r border-black/[0.08] dark:border-white/[0.1]'
  const sep = 'w-5 bg-black/[0.14] dark:bg-white/[0.18] border-b border-black/[0.06] dark:border-white/[0.07]'
  if (!customers.length && !suppliers.length)
    return <p className="text-sm text-muted-foreground py-6 text-center">当天暂无账单</p>
  return <div className="overflow-x-auto rounded-xl border border-black/[0.07] dark:border-white/[0.09]">
    <table className="border-collapse text-sm bg-card table-fixed"
      style={{width: (customers.length + suppliers.length) * 7.5 + 1.25 + 'rem'}}>
      <colgroup>
        {customers.map((col: any) => <col key={col.contact.id} className="w-30"/>)}
        <col className="w-5"/>
        {suppliers.map((col: any) => <col key={col.contact.id} className="w-30"/>)}
      </colgroup>
      <thead>
        <tr className="bg-black/[0.03] dark:bg-white/[0.04]">
          {customers.map((col: any) =>
            <th key={col.contact.id} className={head}>
              <span className="flex flex-col items-center gap-1 break-words leading-tight">
                <BkAvatar name={col.contact.display} url={col.contact.avatar_url}
                  className="w-6 h-6 shrink-0"/>
                <span className="break-words">{col.contact.display}</span></span></th>)}
          <th className={sep} aria-hidden/>
          {suppliers.map((col: any) =>
            <th key={col.contact.id} className={head}>
              <span className="flex flex-col items-center gap-1 break-words leading-tight">
                <BkAvatar name={col.contact.display} url={col.contact.avatar_url}
                  className="w-6 h-6 shrink-0"/>
                <span className="break-words">{col.contact.display}</span></span></th>)}
        </tr>
        <tr className="text-[11px] text-muted-foreground bg-black/[0.02] dark:bg-white/[0.03]">
          {customers.map((col: any) =>
            <th key={col.contact.id} className="px-3 py-1 text-center font-normal border-b border-r border-black/[0.06] dark:border-white/[0.07]">客户</th>)}
          <th className={sep} aria-hidden/>
          {suppliers.map((col: any) =>
            <th key={col.contact.id} className="px-3 py-1 text-center font-normal border-b border-r border-black/[0.06] dark:border-white/[0.07]">供应商</th>)}
        </tr>
        <tr className="font-bold bg-black/[0.04] dark:bg-white/[0.05]">
          {[...customers, null, ...suppliers].map((col: any) =>
            col === null
              ? <th key="sep" className={sep} aria-hidden/>
              : <th scope="col" key={col.contact.id} className={cell}>
                  {mode === 'final'
                    ? <><span className="block text-[#7b1fa2] dark:text-purple-300">
                          {money(col.settlement, symbol)}</span>
                        <span className="block text-[11px] font-normal text-muted-foreground">
                          普通 {money(col.plain, symbol)} {signedMoney(col.settlement - col.plain, symbol)}</span></>
                    : money(col.plain, symbol)}</th>)}
        </tr>
      </thead>
      <tbody>
        {Array.from({length: rows}, (_, index) =>
          <tr key={index} className={index % 2 ? 'bg-black/[0.015] dark:bg-white/[0.02]' : ''}>
            {customers.map((col: any) =>
              <td key={col.contact.id} className={cell}>
                {index < col.amounts.length ? money(col.amounts[index], symbol) : ''}</td>)}
            <td className={sep} aria-hidden/>
            {suppliers.map((col: any) =>
              <td key={col.contact.id} className={cell}>
                {index < col.amounts.length ? money(col.amounts[index], symbol) : ''}</td>)}
          </tr>)}
      </tbody>
      <tfoot>
        <tr className="font-bold bg-black/[0.03] dark:bg-white/[0.04]">
          {customers.map((col: any) =>
            <td key={col.contact.id} className={cell}>
              {money(col.amounts.reduce((a: number, b: number) => a + b, 0), symbol)}</td>)}
          <td className={sep + ' text-[11px] text-center text-muted-foreground'}>
            {mode === 'final' ? '普通总数' : ''}</td>
          {suppliers.map((col: any) =>
            <td key={col.contact.id} className={cell}>
              {money(col.amounts.reduce((a: number, b: number) => a + b, 0), symbol)}</td>)}
        </tr>
        {mode === 'final' && Array.from({length: adjRows}, (_, index) =>
          <tr key={'adj-' + index}>
            {customers.map((col: any) => {
              const adj = col.adjustments[index]
              return <td key={col.contact.id} className={uniqueCell}>
                {adj ? `${adj.product}·${adj.kind} ${-adj.original > 0 ? '+' : ''}${-adj.original}+${adj.original}×${adj.qty}=${adj.unique_value} → ${signedMoney(adj.delta, symbol)}` : ''}</td>
            })}
            <td className={sep + ' text-[11px] text-center text-muted-foreground'}>
              {index === 0 ? '独特调整' : ''}</td>
            {suppliers.map((col: any) => {
              const adj = col.adjustments[index]
              return <td key={col.contact.id} className={uniqueCell}>
                {adj ? `${adj.product}·${adj.kind} ${-adj.original > 0 ? '+' : ''}${-adj.original}+${adj.original}×${adj.qty}=${adj.unique_value} → ${signedMoney(adj.delta, symbol)}` : ''}</td>
            })}
          </tr>)}
      </tfoot>
    </table>
    {mode === 'plain'
      ? <div className="flex flex-wrap gap-x-6 gap-y-1 px-3 py-2.5 text-sm border-t border-black/[0.06] dark:border-white/[0.08]">
          <span>客户总数 <b>{money(totalOf(customers), symbol)}</b></span>
          <span>供应商总数 <b>{money(totalOf(suppliers), symbol)}</b></span>
          <span>差值 <b className={totalOf(customers) === totalOf(suppliers)
            ? 'text-[#046c4e] dark:text-emerald-300' : ''}>
            {money(Math.abs(totalOf(customers) - totalOf(suppliers)), symbol)}</b></span>
        </div>
      : null}
  </div>
}

export function LedgerPage({mode = 'plain'}: {mode?: 'plain' | 'final'}) {
  const {data, busy, run} = useBookkeeping()
  const [region, setRegion] = useState<'all' | 'hk' | 'mo'>('all')
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [view, setView] = useState<'list' | 'table'>('list')
  const plain = mode === 'plain'
  const amountOf = (b: any) => plain ? (b.plain_total ?? b.total) : b.total
  const symbol = data?.settings?.currency_symbol || '¥'
  const day = data?.settings?.bookkeeping_date
  const bills = (data?.bills || []).filter((b: any) =>
    b.date === day && !b.void && (region === 'all' || b.region === region))
  const billDates = [...new Set((data?.bills || [])
    .filter((b: any) => !b.void).map((b: any) => b.date))].sort().reverse()
  const problems = data?.summary?.problems || 0
  const toggle = (id: string) => {
    const next = new Set(expanded)
    if (next.has(id)) next.delete(id); else next.add(id)
    setExpanded(next)
  }
  const section = (role: BkRole) => {
    let total = 0
    const cards = ledgerGroups(data, bills, role)
      .filter((c: any) => !query || c.display.includes(query))
      .map((contact: any) => {
        const mine = contact.bills
        if (!mine.length) return null
        const sub = mine.reduce((sum: number, b: any) => sum + amountOf(b), 0)
        total += sub
        const contactProblems = mine.reduce(
          (sum: number, b: any) => sum + (b.problems || 0), 0)
        const open = expanded.has(contact.id)
        return <section key={contact.id} className="settings-card !py-3 mb-2.5">
          <button type="button" className="w-full flex items-center gap-3 text-left"
            onClick={() => toggle(contact.id)}>
            <BkAvatar name={contact.display} url={contact.avatar_url} className="w-9 h-9"/>
            <span className="flex-1 min-w-0 truncate font-medium">{contact.display}</span>
            <span className="text-xs text-muted-foreground">{mine.length} 笔</span>
            {contactProblems > 0 && <span className="text-xs text-[#fa5151]">{contactProblems} 处待核对</span>}
            <span className="font-semibold">{money(sub, symbol)}</span>
            <span className="text-muted-foreground">{open ? '▾' : '▸'}</span>
          </button>
          {open && <div className="mt-2 space-y-1.5">
            {mine.map((bill: any, index: number) => {
              const billOpen = expanded.has('bill-' + bill.id)
              return <div key={bill.id}
                className="rounded-lg border border-black/[0.05] dark:border-white/[0.07]">
                <button type="button"
                  className="w-full flex items-center gap-2.5 px-3 py-2 text-left text-sm"
                  onClick={() => toggle('bill-' + bill.id)}>
                  <span className="text-muted-foreground">第{index + 1}笔</span>
                  <RegionTag region={bill.region}/>
                  <span className="flex-1 min-w-0 truncate text-xs text-muted-foreground">
                    {bill.source_text || bill.date}</span>
                  {bill.problems > 0 &&
                    <span className="text-xs text-[#fa5151]">{bill.problems} 处待核对</span>}
                  <span className="font-semibold">{money(amountOf(bill), symbol)}</span>
                  <span className="text-muted-foreground">{billOpen ? '▾' : '▸'}</span>
                </button>
                {billOpen && <div className="px-2 pb-2">
                  <BillCard bill={bill} symbol={symbol} run={run} busy={busy}
                    plain={plain} products={data?.products || []}/>
                </div>}
              </div>
            })}
          </div>}
        </section>
      }).filter(Boolean)
    return <div>
      <h3 className="font-semibold mt-5 mb-2.5">{ROLE_LABEL[role]}</h3>
      {cards.length ? cards
        : <p className="text-sm text-muted-foreground">当天暂无账单</p>}
      <section className="settings-card !py-3.5 flex items-center">
        <span className="flex-1">{ROLE_LABEL[role]}总数</span>
        <span className="font-semibold">{money(total, symbol)}</span>
      </section>
    </div>
  }
  const customerTotal = bills.filter((b: any) => b.role === 'customer')
    .reduce((sum: number, b: any) => sum + amountOf(b), 0)
  const supplierTotal = bills.filter((b: any) => b.role === 'supplier')
    .reduce((sum: number, b: any) => sum + amountOf(b), 0)
  const plainOf = (role: BkRole) => bills.filter((b: any) => b.role === role)
    .reduce((sum: number, b: any) => sum + (b.plain_total ?? b.total), 0)
  const diff = customerTotal - supplierTotal
  return <div className="page-shell">
    <header className="page-heading"><h2>{plain ? '总账单' : '最终结算账单'}</h2>
      <p className="text-sm text-muted-foreground mt-1">
        {plain
          ? '按客户和供应商原账金额汇总，特码、平码按账单地区标记。'
          : '结算总数直接写在表头总数行（紫色），紫色行为后面追加的特价/平价调整。'}
        {' '}<DateSwitcher day={day} run={run}/></p></header>
    <div className="flex flex-wrap items-center gap-2 mb-2">
      {([['all', '全部'], ['hk', '香港'], ['mo', '澳门']] as const).map(([value, label]) =>
        <Button key={value} size="sm" variant={region === value ? 'default' : 'outline'}
          onClick={() => setRegion(value)}>{label}</Button>)}
      <div className="relative">
        <Search className="w-4 h-4 absolute left-3 top-2 text-muted-foreground"/>
        <Input className="pl-9 h-8 w-48" placeholder="搜索客户或供应商" value={query}
          onChange={e => setQuery(e.target.value)}/></div>
      <span className="inline-flex rounded-full border border-black/[0.08] dark:border-white/[0.1] p-0.5">
        {([['list', '列表视图'], ['table', '表格视图']] as const).map(([value, label]) =>
          <button key={value} type="button"
            className={`px-3 h-7 rounded-full text-[13px] ${view === value
              ? 'bg-primary text-primary-foreground' : 'text-muted-foreground'}`}
            onClick={() => setView(value)}>{label}</button>)}
      </span>
      <span className="ml-auto flex gap-2">
        <AiAnalyzeDialog data={data} run={run} busy={busy}/>
        <Button size="sm" variant="outline"
          onClick={() => void exportAndOpen({format: 'html'})}><FileText/>导出总账单</Button>
        <Button size="sm" variant="outline"
          onClick={() => void exportAndOpen({format: 'csv'})}><Download/>导出 CSV</Button>
        <Button size="sm" variant="outline"
          onClick={async () => {
            const result = await run('export-table', 'bookkeeping_export_table',
              {mode, region})
            if (result?.path) {
              toast.success('表格已导出', {description: result.path})
              await call('open_bookkeeping', {path: result.path})
            }
          }}><Download/>导出表格</Button>
        <Button size="sm" onClick={async () => {
            const result = await run('export-excel', 'bookkeeping_export_excel', {})
            if (result?.path) {
              toast.success('Excel 已导出（总账单/结算账单/账明细/结算明细）',
                {description: result.path})
              await call('open_bookkeeping', {path: result.path})
            }
          }}><Download/>导出 Excel</Button>
      </span>
    </div>
    {billDates.length > 1 && <div className="flex flex-wrap items-center gap-1.5 mb-2 text-xs text-muted-foreground">
      有账单的日期：
      {billDates.map((d: string) =>
        <Button key={d} size="sm" variant={d === day ? 'default' : 'outline'}
          className="h-7 text-xs"
          onClick={() => void run('settings', 'bookkeeping_save_settings',
            {settings: {bookkeeping_date: d}})}>{d}</Button>)}
    </div>}
    {problems > 0 && <p className="text-sm text-[#fa5151] text-center py-1">
      有 {problems} 处待核对，点联系人进聊天修改</p>}
    <div className="sticky top-0 z-20 -mx-1 px-1 py-2 bg-background/95 backdrop-blur">
      <section className="settings-card !py-3 flex flex-wrap items-center gap-x-8 gap-y-1
          shadow-sm">
        {plain
          ? <><span className="text-sm">客户总数
                <b className="ml-2 text-base">{money(customerTotal, symbol)}</b></span>
              <span className="text-sm">供应商总数
                <b className="ml-2 text-base">{money(supplierTotal, symbol)}</b></span></>
          : <><span className="text-sm tabular-nums">客户普通
                <b className="ml-2 text-base">{money(plainOf('customer'), symbol)}</b>
                <b className="ml-1.5 text-[#7b1fa2] dark:text-purple-300">
                  {signedMoney(customerTotal - plainOf('customer'), symbol)}</b>
                <span className="ml-1.5">= 结算</span>
                <b className="ml-1.5 text-base text-[#7b1fa2] dark:text-purple-300">
                  {money(customerTotal, symbol)}</b></span>
              <span className="text-sm tabular-nums">供应商普通
                <b className="ml-2 text-base">{money(plainOf('supplier'), symbol)}</b>
                <b className="ml-1.5 text-[#7b1fa2] dark:text-purple-300">
                  {signedMoney(supplierTotal - plainOf('supplier'), symbol)}</b>
                <span className="ml-1.5">= 结算</span>
                <b className="ml-1.5 text-base text-[#7b1fa2] dark:text-purple-300">
                  {money(supplierTotal, symbol)}</b></span></>}
        <span className="text-sm ml-auto">差值{diff !== 0 &&
          <span className="text-xs text-muted-foreground ml-1.5">
            {diff > 0 ? '客户多' : '供应商多'}</span>}
          <b className={`ml-2 text-base ${diff === 0
            ? 'text-[#046c4e] dark:text-emerald-300' : ''}`}>
            {money(Math.abs(diff), symbol)}</b></span>
      </section>
    </div>
    {view === 'table'
      ? <LedgerTable data={data} bills={bills} symbol={symbol} mode={mode}/>
      : <>{section('customer')}{section('supplier')}</>}
    <section className="settings-card !py-4 flex items-center mt-5">
      <span className="flex-1">差值{diff !== 0 &&
        <span className="text-xs text-muted-foreground ml-2">
          {diff > 0 ? '客户多' : '供应商多'}</span>}</span>
      <span className={`text-lg font-semibold ${diff === 0 ? 'text-[#046c4e] dark:text-emerald-300' : ''}`}>
        {money(Math.abs(diff), symbol)}</span>
    </section>
  </div>
}

/** One calc line: formula left, amount right-aligned tabular. */
function CalcLine({line, symbol}: {line: string, symbol: string}) {
  const unique = line.includes('独特调整')
  let formula = line, amount = ''
  const arrow = line.lastIndexOf('→'), eq = line.lastIndexOf('=')
  if (arrow >= 0) {
    formula = line.slice(0, arrow + 1).trim()
    amount = line.slice(arrow + 1).trim()
  } else if (eq >= 0) {
    formula = line.slice(0, eq + 1).trim()
    amount = line.slice(eq + 1).trim()
  }
  const numeric = /^-?\d+$/.test(amount)
  return <div className={`flex items-baseline gap-4 px-2 py-[3px] rounded-md
      ${unique ? 'bg-[#faf5ff] text-[#7b1fa2] dark:bg-purple-950/30 dark:text-purple-300 font-semibold' : ''}`}>
    <span className="flex-1 min-w-0 break-all leading-relaxed">{formula}</span>
    <span className="text-right font-semibold tabular-nums whitespace-nowrap">
      {numeric ? money(Number(amount), symbol) : amount}</span>
  </div>
}

function DetailTag({children, tone = ''}: {children: any, tone?: string}) {
  const style = tone === 'warn'
    ? 'bg-[#fff1f1] text-[#fa5151] dark:bg-[#fa5151]/10'
    : tone === 'adj'
      ? 'bg-[#fff8e1] text-[#8a6d00] dark:bg-[#8a6d00]/20 dark:text-[#ffd54f]'
      : tone === 'unique'
        ? 'bg-[#f3e8fd] text-[#7b1fa2] dark:bg-purple-950/50 dark:text-purple-300'
        : 'bg-black/[0.05] text-muted-foreground dark:bg-white/[0.08]'
  return <span className={`text-[11px] leading-none px-2 py-1 rounded-full ${style}`}>
    {children}</span>
}

/** 账明细 (plain: originals only, 特价/平价 never counted) and
 *  结算明细 (final: same bills, purple unique adjustments appended
 *  after all bills; settlement total in the top total row). Same
 *  two-column layout as the mobile report, data from excel_data. */
export function DetailPage({mode = 'plain'}: {mode?: 'plain' | 'final'}) {
  const {data, run} = useBookkeeping()
  const [reportData, setReportData] = useState<any>(null)
  const [role, setRole] = useState<BkRole>('customer')
  const [person, setPerson] = useState('')
  const plain = mode === 'plain'
  const symbol = data?.settings?.currency_symbol || '¥'
  const day = data?.settings?.bookkeeping_date
  useEffect(() => {
    if (!day) return
    let alive = true
    call('bookkeeping_excel_data', {date: day})
      .then(result => { if (alive) setReportData(result) })
      .catch(e => { if (alive) report(e) })
    return () => { alive = false }
  }, [day, data?.bills])
  const entries: any[] = (plain ? reportData?.detail_plain
    : reportData?.detail_final) || []
  const people: {contact: string, bills: any[]}[] = []
  for (const entry of entries.filter((e: any) => e.role === role)) {
    let group = people.find(p => p.contact === entry.contact)
    if (!group) { group = {contact: entry.contact, bills: []}; people.push(group) }
    group.bills.push(entry)
  }
  const current = people.find(p => p.contact === person) || people[0]
  const plainTotal = current?.bills.reduce(
    (sum: number, b: any) => sum + b.plain_total, 0) || 0
  const adjustTotal = current?.bills.reduce(
    (sum: number, b: any) => sum + (b.adjustment_total || 0), 0) || 0
  const finalTotal = current?.bills.reduce(
    (sum: number, b: any) => sum + b.final_total, 0) || 0
  return <div className="page-shell">
    <header className="page-heading"><h2>{plain ? '账明细' : '结算明细'}</h2>
      <p className="text-sm text-muted-foreground mt-1">
        {plain
          ? '只看原账：原文和原值公式，特价/平价独特产品不参与金额（命中只做小标记）。'
          : '结算总数在顶部总数行；前面与账明细完全一样，后面紫色追加特价/平价调整（减原值、加独特值）。'}
        {' '}<DateSwitcher day={day} run={run}/></p></header>
    <div className="flex flex-wrap items-center gap-2 mb-3">
      <span className="inline-flex rounded-full border border-black/[0.08] dark:border-white/[0.1] p-0.5">
        {(['customer', 'supplier'] as BkRole[]).map(value =>
          <button key={value} type="button"
            className={`px-4 h-8 rounded-full text-sm ${role === value
              ? 'bg-primary text-primary-foreground font-semibold'
              : 'text-muted-foreground'}`}
            onClick={() => { setRole(value); setPerson('') }}>
            {ROLE_LABEL[value]}</button>)}
      </span>
      {people.map(group =>
        <button key={group.contact} type="button"
          className={`px-3.5 h-8 rounded-full text-sm border ${current?.contact === group.contact
            ? 'bg-primary text-primary-foreground border-primary font-semibold'
            : 'border-black/[0.1] dark:border-white/[0.12] text-muted-foreground'}`}
          onClick={() => setPerson(group.contact)}>
          {group.contact}（{group.bills.length}笔）</button>)}
    </div>
    {!current
      ? <p className="text-sm text-muted-foreground py-10 text-center">
          这一天没有{ROLE_LABEL[role]}的账</p>
      : <div className="overflow-x-auto rounded-xl border border-black/[0.07] dark:border-white/[0.09]">
        <table className="w-full table-fixed border-collapse text-[15px] bg-card min-w-[760px]">
          <colgroup><col className="w-[56%]"/><col/></colgroup>
          <thead>
            <tr className="bg-[#f3e8fd] dark:bg-purple-950/60">
              <td className="px-4 py-3 border-b-2 border-[#e2d4f7] dark:border-purple-900">
                <span className="font-bold text-base">{current.contact}</span>
                <span className="block text-xs text-muted-foreground mt-0.5">
                  共 {current.bills.length} 笔 · {day}</span></td>
              <td className="px-4 py-3 border-b-2 border-[#e2d4f7] dark:border-purple-900 text-right tabular-nums">
                {plain
                  ? <><span className="block text-xs font-semibold text-muted-foreground">
                        普通总数（不含特价/平价）</span>
                      <span className="block text-xl font-bold mt-0.5">
                        {money(plainTotal, symbol)}</span></>
                  : <><span className="block text-[13px] font-semibold text-muted-foreground">
                        普通 {money(plainTotal, symbol)}
                        <span className="mx-1.5">+</span>独特调整 {signedMoney(adjustTotal, symbol)}
                      </span>
                      <span className="block text-xl font-bold mt-0.5">
                        结算总数 {money(finalTotal, symbol)}</span></>}
              </td>
            </tr>
            <tr className="bg-black/[0.03] dark:bg-white/[0.04] text-sm text-muted-foreground">
              <td className="px-4 py-2 font-semibold border-b border-black/[0.07] dark:border-white/[0.09] border-r">
                聊天记录原文</td>
              <td className="px-4 py-2 font-semibold border-b border-black/[0.07] dark:border-white/[0.09]">
                计算结果
                <span className="ml-2 text-xs font-normal text-muted-foreground/70">
                  {plain ? '原值，不算特价/平价' : '前面与账明细一致，调整追加在后'}</span></td>
            </tr>
          </thead>
          <tbody>
            {current.bills.map((bill: any, index: number) => {
              const warn = bill.status && bill.status !== '正常'
              return <tr key={index}
                className={index % 2 ? 'bg-black/[0.018] dark:bg-white/[0.025]' : ''}>
                <td className="px-4 py-3.5 align-top border-b-2 border-black/[0.06] dark:border-white/[0.08] border-r">
                  <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground mb-1.5">
                    <span className="tabular-nums">{bill.time}</span>
                    <DetailTag>{bill.region_label}</DetailTag>
                    <DetailTag>{bill.source}</DetailTag>
                    {warn && <DetailTag tone={bill.status.includes('补差') ? 'adj' : 'warn'}>
                      {bill.status}</DetailTag>}
                    {plain && (bill.unique_marks || []).map((mark: any, i: number) =>
                      <DetailTag key={i} tone="unique">
                        {mark.product}·{mark.kind}不计</DetailTag>)}
                  </div>
                  <pre className="whitespace-pre-wrap break-all font-sans text-[15px] leading-relaxed">
                    {bill.recognized_text}</pre>
                </td>
                <td className="px-3 py-3.5 align-top border-b-2 border-black/[0.06] dark:border-white/[0.08]">
                  {String(bill.calc_text || '').split('\n').filter(Boolean)
                    .map((line: string, i: number) =>
                      <CalcLine key={i} line={line} symbol={symbol}/>)}
                  <div className="flex items-baseline justify-between gap-4
                      border-t border-black/[0.07] dark:border-white/[0.09]
                      mt-2 pt-2 px-2 font-bold tabular-nums">
                    <span>本笔合计</span>
                    <span>{money(bill.plain_total, symbol)}</span>
                  </div>
                </td>
              </tr>
            })}
            {!plain && <>
              <tr className="bg-[#f3e8fd] dark:bg-purple-950/50">
                <td colSpan={2} className="px-4 py-2.5 font-extrabold text-[#7b1fa2] dark:text-purple-300 border-b border-[#e2d4f7] dark:border-purple-900">
                  特价/平价调整（追加）</td>
              </tr>
              {current.bills.flatMap((bill: any) =>
                (bill.unique_adjustments || []).map((adj: any) => ({...adj, time: bill.time})))
                .map((adj: any, i: number) =>
                  <tr key={'unique-' + i} className="bg-[#faf5ff] dark:bg-purple-950/20 text-[#7b1fa2] dark:text-purple-300">
                    <td className="px-4 py-3 align-top border-b border-[#efe6fb] dark:border-purple-900/60 border-r">
                      <div className="flex flex-wrap items-center gap-1.5 text-xs mb-1.5">
                        <span className="tabular-nums">{adj.time}</span>
                        <DetailTag tone="unique">{adj.kind}</DetailTag>
                      </div>
                      <span className="font-semibold">{adj.product}</span>
                    </td>
                    <td className="px-3 py-3 align-top border-b border-[#efe6fb] dark:border-purple-900/60">
                      <CalcLine line={adj.text} symbol={symbol}/>
                    </td>
                  </tr>)}
              {!current.bills.some((b: any) => (b.unique_adjustments || []).length) &&
                <tr className="bg-[#faf5ff] dark:bg-purple-950/20 text-[#7b1fa2] dark:text-purple-300">
                  <td colSpan={2} className="px-4 py-3">没有特价/平价调整</td>
                </tr>}
            </>}
          </tbody>
        </table>
      </div>}
  </div>
}

export function ReconcilePage() {
  const {data, busy, run} = useBookkeeping()
  const [view, setView] = useState<'pending' | 'all'>('pending')
  const day = data?.settings?.bookkeeping_date
  const symbol = data?.settings?.currency_symbol || '¥'
  const bills = (data?.bills || []).filter((b: any) =>
    b.date === day && !b.void && !b.dup_suppressed)
  const suppliers = bills.filter((b: any) => b.role === 'supplier')
  const missing = bills.filter((b: any) => b.role === 'customer' && b.forward_status === 'missing')
  const pending = suppliers.filter((b: any) => b.match_status !== 'matched')
  const shown = view === 'all' ? suppliers : pending
  const original = (bill: any) => <div className="mt-3">
    <p className="text-xs text-muted-foreground">{bill.display} · {bill.source_time || bill.date}</p>
    {bill.source_text && <p className="text-sm whitespace-pre-wrap break-words my-2">{bill.source_text}</p>}
    {bill.source_kind === 'image' && bill.session && bill.source_message_ids?.[0] && (() => {
      const [shard, localId, serverId] = String(bill.source_message_ids[0]).split(':')
      return <LocalMediaPreview hint={{scope: bill.scope || data?.scope, session: bill.session,
        shard: Number(shard), local_id: Number(localId), server_id: serverId, kind: 'image'}}/>
    })()}
  </div>
  return <div className="page-shell">
    <header className="page-heading"><h2>转发核对</h2>
      <p className="text-sm text-muted-foreground mt-1">
        按原文、原图和发送时间逐条核对。AI 会把待核对的原文或原图发送给已配置的模型，建议经确认后计入供应商账。
      </p><DateSwitcher day={day} run={run}/></header>
    <section className="settings-card flex flex-wrap gap-4 text-sm">
      <span>已匹配 {suppliers.length - pending.length} 条</span>
      <span className="text-amber-600">供应商待核查 {pending.length} 条</span>
      <span className="text-amber-600">客户未找到转发 {missing.length} 条</span>
      <Button size="sm" variant="outline" disabled={!!busy
          || (data?.analyze_jobs || []).some((j: any) => j.status === 'running')}
        onClick={async () => {
          const result = await run('refresh-forwards', 'bookkeeping_analyze_all',
            {role: 'supplier', start: day, end: day})
          if (result) toast.info(result.already_running
            ? '正在识别中…' : '已在后台重新识别供应商，可切换菜单')
        }}>重新核对</Button>
      <Button size="sm" disabled={!!busy || !pending.length} onClick={async () => {
        const result = await run('ai-match-day', 'bookkeeping_ai_match_forwards', {day})
        if (result) {
          toast.success('AI 核对完成，找到 ' + result.ai_suggested + ' 条候选')
          if (result.ai_failed) toast.warning(result.ai_failed + ' 条核对失败，可以逐条重试')
        }
      }}>{busy === 'ai-match-day' ? 'AI 正在比对…' : 'AI 核对待匹配'}</Button>
    </section>
    <div className="flex gap-2 my-3">
      <Button size="sm" variant={view === 'pending' ? 'default' : 'outline'}
        onClick={() => setView('pending')}>待核查</Button>
      <Button size="sm" variant={view === 'all' ? 'default' : 'outline'}
        onClick={() => setView('all')}>全部转发</Button>
    </div>
    {shown.map((bill: any) => <section className="settings-card" key={bill.id}>
      <BillCard bill={bill} symbol={symbol} run={run} busy={busy} products={data?.products || []}/>
      {original(bill)}
      {bill.match_status !== 'matched' && <label className="block text-sm mt-3">
        人工确认对应客户原单
        <select className="block w-full mt-2 rounded border p-2 bg-background" value=""
          disabled={!!busy} onChange={event => {
            const id = event.target.value
            const customer = (data?.bills || []).find((b: any) => b.id === id)
            if (customer && window.confirm('确认对应客户 ' + customer.display + ' 的原单？'))
              void run('match-' + bill.id, 'bookkeeping_match_forward',
                {id: bill.id, customer_bill_id: id})
          }}>
          <option value="">选择核实后的客户原单</option>
          {(data?.bills || []).filter((b: any) => b.role === 'customer' && !b.void
            && !b.dup_suppressed && b.forward_status === 'missing'
            && (b.source_time || b.date) <= (bill.source_time || bill.date))
            .map((b: any) => <option value={b.id} key={b.id}>
              {b.display} · {b.source_time || b.date} · {b.source_text || '图片'}
            </option>)}
        </select>
      </label>}
      {bill.match_status === 'ambiguous' && <p className="text-sm text-amber-600 mt-2">
        候选客户 {(bill.match_candidates || []).map((c: any) => c.display + ' ' + c.time).join('、')}
      </p>}
    </section>)}
    {!shown.length && <p className="text-sm text-muted-foreground my-4">当前筛选下没有转发记录。</p>}
    <h3 className="font-medium mt-6 mb-3">客户未找到对应转发</h3>
    {missing.map((bill: any) => <section className="settings-card" key={bill.id}>
      {original(bill)}
      <BillCard bill={bill} symbol={symbol} run={run} busy={busy} products={data?.products || []}/>
    </section>)}
    {!missing.length && <p className="text-sm text-muted-foreground">当前客户账均已找到对应转发。</p>}
  </div>
}

export function ProductsPage() {
  const {data, busy, run} = useBookkeeping()
  const [query, setQuery] = useState('')
  const [editing, setEditing] = useState<any>(null)
  const [includeQuery, setIncludeQuery] = useState('')
  const products = data?.products || []
  const byId = useMemo(() => Object.fromEntries(products.map((p: any) => [p.id, p])), [products])
  const save = async () => {
    if (!editing.name.trim()) { toast.error('名称不能为空'); return }
    if (editing.kind === 'package' && !editing.includes.length) {
      toast.error('套餐至少勾选 1 个产品'); return
    }
    const result = await run('product', 'bookkeeping_save_product', {product: editing})
    if (result) { setEditing(null); toast.success('产品已保存') }
  }
  const group = (kind: string, title: string) => {
    const rows = products.filter((p: any) => p.kind === kind)
      .filter((p: any) => !query || p.name.includes(query))
    return <div>
      <h3 className="text-sm text-muted-foreground mt-5 mb-2">{title}（{rows.length}）</h3>
      <section className="settings-card !py-2 divide-y divide-black/[0.04] dark:divide-white/[0.06]">
        {!rows.length && <p className="text-sm text-muted-foreground py-3">
          {query ? '没有匹配的产品' : '暂无'}</p>}
        {rows.map((p: any) => <div key={p.id} className="flex items-center gap-3 py-2.5">
          <div className="min-w-0 flex-1">
            <span className="font-medium">{p.name}</span>
            <span className={`ml-2 text-[11px] px-1.5 py-0.5 rounded ${
              kind === 'single'
                ? 'bg-[#e7f8ef] text-[#067647] dark:bg-[#067647]/20'
                : 'bg-[#fff3e0] text-[#d97c06] dark:bg-[#d97c06]/20'}`}>
              {kind === 'single' ? '单个' : '套餐'}</span>
            {kind === 'package' && <div className="text-xs text-muted-foreground mt-0.5 truncate">
              包含：{p.includes.map((id: string) => byId[id]?.name).filter(Boolean).join('、')}
              （共 {p.includes.length} 个）</div>}
          </div>
          <button type="button" className="text-sm text-primary px-1.5"
            onClick={() => setEditing({...p, includes: [...p.includes]})}>编辑</button>
          <button type="button" className="text-sm text-[#fa5151] px-1.5" disabled={!!busy}
            onClick={() => window.confirm('删除产品？删除后套餐包含中也会移除，已记账单不受影响。')
              && void run('product', 'bookkeeping_delete_product', {product_id: p.id})}>删除</button>
        </div>)}
      </section>
    </div>
  }
  return <div className="page-shell">
    <div className="flex items-center gap-2 mb-1">
      <h2 className="text-lg font-semibold">产品设置</h2>
      <span className="text-sm text-muted-foreground">{products.length} 个产品</span>
      <span className="ml-auto flex gap-2">
        <Button size="sm" variant="outline" disabled={!!busy}
          onClick={async () => {
            const result = await run('import', 'bookkeeping_import_products')
            if (result) toast.success(result.imported
              ? `已从账单导入 ${result.imported} 个产品` : '账单里没有新产品')
          }}>从账单导入</Button>
        <Button size="sm" onClick={() =>
          setEditing({id: '', name: '', kind: 'single', includes: []})}>
          <Plus/>新增产品</Button>
      </span>
    </div>
    <p className="text-xs text-muted-foreground mb-3">
      账上只能出现这里设置好的产品，价格从聊天报价里取。套餐报价是套餐内每个产品的价格，
      总价按包含数量算：如汽车含轮子、方向盘 2 个产品，发「汽车35」记 2*35=70，
      展开可看每个产品 35。套餐内价格与单独记该产品的价格互不影响。
      已带数字产品 1~49、生肖、平特生肖、波色和大小单双套餐；49 单列和码。
      民间玩法套餐按配置号码集合展开，删掉后不会自动加回。
    </p>
    <div className="relative max-w-sm">
      <Search className="w-4 h-4 absolute left-3 top-2.5 text-muted-foreground"/>
      <Input className="pl-9 h-9" placeholder="搜索产品" value={query}
        onChange={e => setQuery(e.target.value)}/></div>
    {editing && <section className="settings-card mt-4 space-y-3">
      <h3 className="font-semibold">{editing.id ? '编辑产品' : '新增产品'}</h3>
      <label className="block text-sm"><span className="text-muted-foreground">产品名称</span>
        <Input className="mt-1" placeholder="填写产品名称" value={editing.name}
          onChange={e => setEditing({...editing, name: e.target.value})}/></label>
      <div>
        <span className="text-sm text-muted-foreground">类型</span>
        <div className="flex gap-2 mt-1.5">
          <Button size="sm" variant={editing.kind === 'single' ? 'default' : 'outline'}
            onClick={() => setEditing({...editing, kind: 'single'})}>单个产品</Button>
          <Button size="sm" variant={editing.kind === 'package' ? 'default' : 'outline'}
            onClick={() => setEditing({...editing, kind: 'package'})}>套餐</Button>
        </div>
      </div>
      {editing.kind === 'package' && <div>
        <span className="text-sm text-muted-foreground">
          包含的产品（勾选，已选 {editing.includes.length} 个）</span>
        <Input className="mt-1.5 h-8" placeholder="搜索单个产品" value={includeQuery}
          onChange={e => setIncludeQuery(e.target.value)}/>
        <div className="max-h-56 overflow-y-auto mt-2 grid grid-cols-2 sm:grid-cols-3 gap-1">
          {products.filter((p: any) => p.kind === 'single' && p.id !== editing.id)
            .filter((p: any) => !includeQuery || p.name.includes(includeQuery))
            .map((p: any) => <label key={p.id}
              className="flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-black/[0.04] dark:hover:bg-white/[0.04] cursor-pointer text-sm">
              <input type="checkbox" checked={editing.includes.includes(p.id)}
                onChange={e => setEditing({...editing, includes: e.target.checked
                  ? [...editing.includes, p.id]
                  : editing.includes.filter((id: string) => id !== p.id)})}/>
              {p.name}</label>)}
        </div>
      </div>}
      <div className="flex gap-2">
        <Button size="sm" disabled={busy === 'product'} onClick={() => void save()}>保存</Button>
        <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>取消</Button>
      </div>
    </section>}
    {group('single', '单个产品')}
    {group('package', '套餐')}
  </div>
}

const PRESETS: Record<string, any> = {
  deepseek: {label: 'DeepSeek', api_base_url: 'https://api.deepseek.com/chat/completions', model: 'deepseek-flash', vision_model: ''},
  openai: {label: 'OpenAI', api_base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', vision_model: 'gpt-4o-mini'},
  qwen: {label: '通义千问', api_base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus', vision_model: 'qwen-vl-plus'},
  kimi: {label: 'Kimi', api_base_url: 'https://api.moonshot.cn/v1', model: 'moonshot-v1-8k', vision_model: 'moonshot-v1-8k-vision-preview'},
  custom: {label: '自定义（OpenAI 兼容）'},
}

export function BookkeepingSettings() {
  const {data, busy, run, reload} = useBookkeeping()
  const [form, setForm] = useState<any>(null)
  const [confirmClear, setConfirmClear] = useState(false)
  useEffect(() => { if (data?.settings && !form) setForm({...data.settings}) }, [data, form])
  if (!form) return <section className="settings-card text-sm text-muted-foreground">
    加载记账设置…</section>
  const set = (key: string, value: any) => setForm({...form, [key]: value})
  const save = async (patch: any = {}) => {
    const result = await run('settings', 'bookkeeping_save_settings',
      {settings: {...form, ...patch}})
    if (result) {
      setForm({...result.settings})
      toast.success('记账设置已保存')
    }
    return result
  }
  const test = async (which = 1) => {
    const result = await run('test' + which, 'bookkeeping_test_ai',
      {settings: form, which})
    if (result) toast.success(`模型${which}连接成功`,
      {description: result.message || result.reply || ''})
  }
  const parseNow = async (full = false) => {
    const result = await run('parse-all', 'bookkeeping_parse_all', {full})
    if (!result) return
    toast.info(result.already_running
      ? '正在解析出账…'
      : '已在后台同步并解析出账，可切换菜单，完成后会提示')
  }
  const shiftDay = (days: number) => {
    const date = new Date(form.bookkeeping_date + 'T00:00:00')
    date.setDate(date.getDate() + days)
    const next = date.toISOString().slice(0, 10)
    set('bookkeeping_date', next)
    void save({bookkeeping_date: next})
  }
  const todayStr = new Date().toISOString().slice(0, 10)
  const products = data?.products || []
  const saveSpecials = (list: any[]) => {
    set('special_products', list)
    void save({special_products: list.filter((e: any) => e.product_id)})
  }
  const specialListWith = (region: string, kind: string, index: number,
                           patch: any) => {
    const list = [...(form.special_products || [])]
    const matches = list.map((e: any, i: number) => ({e, i}))
      .filter(({e}: any) => e.region === region &&
        (kind === 'special' ? e.kind !== 'flat' : e.kind === 'flat'))
    if (matches[index]) {
      list[matches[index].i] = {...list[matches[index].i], ...patch}
    } else {
      list.push({product_id: '', region, kind, qty: 1, ...patch})
    }
    return list
  }
  const setSpecialLocal = (region: string, kind: string, index: number,
                           patch: any) =>
    set('special_products', specialListWith(region, kind, index, patch))
  const setSpecialEntry = (region: string, kind: string, index: number,
                           patch: any) =>
    saveSpecials(specialListWith(region, kind, index, patch))
  const field = (label: string, key: string, props: any = {}) =>
    <label className="block text-sm"><span className="text-muted-foreground">{label}</span>
      <Input className="mt-1" value={form[key] ?? ''} {...props}
        onChange={(e: any) => set(key, e.target.value)}/></label>
  const selectCls = 'mt-1 h-9 w-full rounded-lg border border-black/[0.06] dark:border-white/[0.08] bg-transparent px-2 text-sm'
  return <div className="space-y-5">
    <section className="settings-card space-y-3">
      <h3 className="font-semibold">大模型（客户/供应商分工）</h3>
      <p className="text-xs text-muted-foreground">
        模型1识别客户的账，模型2识别供应商的账。同一张图片（客户发来、你转发给供应商）
        如果两边识别出的账不一致，会自动用 AI 仔细重新识别一次裁决，两边账单一起修正。
        两个模型最好来自不同服务商、都支持视觉。聊天文本与图片只在点识别/测试连接时
        发送到对应接口，API Key 只保存在本机。</p>
      <h4 className="text-sm font-semibold pt-1">模型1（识别客户账）</h4>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label className="block text-sm"><span className="text-muted-foreground">服务商预设</span>
          <select className={selectCls} value={form.provider || 'custom'}
            onChange={e => {
              const preset = PRESETS[e.target.value]
              setForm({...form, provider: e.target.value,
                ...(preset?.api_base_url ? {
                  api_base_url: preset.api_base_url, model: preset.model,
                  model_2: preset.vision_model} : {})})
            }}>
            {Object.entries(PRESETS).map(([value, preset]) =>
              <option key={value} value={value}>{preset.label}</option>)}
          </select></label>
        <label className="block text-sm"><span className="text-muted-foreground">识别方式</span>
          <select className={selectCls} value={form.analysis_mode || 'ai'}
            onChange={e => set('analysis_mode', e.target.value)}>
            <option value="ai">AI 识别（文本 + 图片）</option>
            <option value="local">本地规则（离线，仅简写报价清单）</option>
          </select></label>
        {field('接口地址（Base URL）', 'api_base_url',
          {placeholder: 'https://api.deepseek.com/chat/completions'})}
        <label className="block text-sm"><span className="text-muted-foreground">
          API Key{form.api_key_set ? `（已保存 ${form.api_key_masked}，留空不修改）` : ''}</span>
          <Input className="mt-1" type="password" placeholder="sk-…" value={form.api_key || ''}
            onChange={e => set('api_key', e.target.value)}/></label>
        {field('模型1名称', 'model', {placeholder: '如 deepseek-flash'})}
      </div>
      <h4 className="text-sm font-semibold pt-2">模型2（识别供应商账）</h4>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {field('模型2接口地址（留空同模型1）', 'api_base_url_2',
          {placeholder: 'https://…（留空同模型1）'})}
        <label className="block text-sm"><span className="text-muted-foreground">
          模型2 API Key{form.api_key_2_set ? `（已保存 ${form.api_key_2_masked}，留空不修改）` : '（留空同模型1）'}</span>
          <Input className="mt-1" type="password" placeholder="sk-…"
            value={form.api_key_2 || ''}
            onChange={e => set('api_key_2', e.target.value)}/></label>
        {field('模型2名称（留空则供应商也用模型1）', 'model_2',
          {placeholder: '如 qwen-vl-plus'})}
      </div>
      {!form.model_2 && <p className="text-xs text-[#d97c06]">
        还没配置模型2：供应商账暂时也用模型1识别，同一张图两边会是同一模型的结果。</p>}
      <details>
        <summary className="text-sm text-muted-foreground cursor-pointer">高级识别设置</summary>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mt-3">
          {field('温度', 'temperature', {type: 'number', step: '0.1', min: 0, max: 2})}
          {field('每批超时（秒）', 'timeout_seconds', {type: 'number', min: 5})}
          {field('每批消息数（最多10）', 'batch_size', {type: 'number', min: 5, max: 10})}
          {field('每批最多图片', 'max_images_per_batch', {type: 'number', min: 0})}
          {field('并发调用数', 'concurrency', {type: 'number', min: 1, max: 16})}
        </div>
        <div className="flex flex-wrap gap-4 mt-3 text-sm">
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={!!form.include_images}
              onChange={e => set('include_images', e.target.checked)}/>识别图片</label>
          <span className="flex items-center text-muted-foreground">
            客户按对方发的消息记账，供应商按自己发的消息记账</span>
        </div>
        <label className="block text-sm mt-3">
          <span className="text-muted-foreground">自定义识别规则（补充给 AI）</span>
          <textarea className="mt-1 w-full rounded-lg border border-black/[0.08] dark:border-white/[0.1] bg-transparent p-2 text-sm"
            rows={2} value={form.custom_prompt || ''}
            onChange={e => set('custom_prompt', e.target.value)}/></label>
      </details>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={busy === 'test1'}
          onClick={() => void test(1)}>
          {busy === 'test1' ? '连接中…' : '测试模型1'}</Button>
        <Button size="sm" variant="outline" disabled={busy === 'test2'}
          onClick={() => void test(2)}>
          {busy === 'test2' ? '连接中…' : '测试模型2'}</Button>
        <Button size="sm" disabled={busy === 'settings'} onClick={() => void save()}>保存</Button>
      </div>
      <p className="text-xs text-muted-foreground">
        试试这样发：汽车10，轮子20 ／ 1 35 ／ 马35（套餐按内含产品个数乘）</p>
    </section>

    <section className="settings-card space-y-3">
      <h3 className="font-semibold">手机报告页面</h3>
      <p className="text-xs text-muted-foreground">
        Moect 启动时自动开启，同一 Wi-Fi 下手机浏览器打开下面的报告
        页面地址，输密码就能只读查看总账单、结算账单、账明细和结算明细，不用
        安装 App、不用填令牌。数据仍只存在这台电脑上；电脑关机或
        Moect 关闭后手机就连不上。</p>
      <label className="flex items-center gap-2 text-sm cursor-pointer">
        <input type="checkbox" checked={!!form.api_server_enabled}
          onChange={e => {
            set('api_server_enabled', e.target.checked)
            void save({api_server_enabled: e.target.checked})
          }}/>
        开启手机报告页面
        {form.api_server_enabled && (form.api_server_running
          ? <span className="text-xs text-[#067647]">● 服务运行中</span>
          : <span className="text-xs text-muted-foreground">● 启动中…</span>)}
      </label>
      {form.api_server_error && <p className="text-xs text-[#c62828]">
        {form.api_server_error}</p>}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {field('端口', 'api_server_port', {type: 'number', min: 1024, max: 65535})}
        <label className="block text-sm">
          <span className="text-muted-foreground">
            手机报告密码（6位数字{form.mobile_pin_set ? '，已设置，留空不修改' : '，未设置时报告页无锁屏'}）</span>
          <Input className="mt-1" type="password" inputMode="numeric"
            maxLength={6} placeholder="请输入6位数字密码"
            value={form.mobile_pin || ''}
            onChange={e => set('mobile_pin',
              e.target.value.replace(/\D/g, '').slice(0, 6))}/></label>
        <label className="block text-sm">
          <span className="text-muted-foreground">访问令牌（安卓 App / 下载 Excel 用，报告页面不需要）</span>
          <span className="flex gap-2 mt-1">
            <Input readOnly value={form.api_server_token || '开启后自动生成'}
              onFocus={e => e.target.select()}/>
            <Button size="sm" variant="outline" className="shrink-0"
              disabled={!form.api_server_token}
              onClick={() => {
                void navigator.clipboard?.writeText(form.api_server_token)
                toast.success('令牌已复制')
              }}>复制</Button>
          </span></label>
      </div>
      <p className="text-sm">
        手机报告页面地址：
        <b>{form.api_server_lan_ip
          ? `http://${form.api_server_lan_ip}:${form.api_server_port || 8765}/m`
          : `http://这台电脑的局域网 IP:${form.api_server_port || 8765}/m`}</b>
        {!form.api_server_lan_ip &&
          '（没检测到局域网 IP，请在电脑网络设置里查看）'}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" disabled={busy === 'settings'}
          onClick={() => void save()}>保存</Button>
        <Button size="sm" variant="outline" disabled={busy === 'export-html'}
          onClick={async () => {
            const result = await run('export-html',
              'bookkeeping_export_html',
              {date: form.bookkeeping_date || undefined})
            if (result?.path) {
              toast.success('账单已导出（与手机报告页面同版式）',
                {description: result.path})
              await call('open_bookkeeping', {path: result.path})
            }
          }}><Download/>{busy === 'export-html' ? '导出中…' : '导出账单'}</Button>
        <span className="text-xs text-muted-foreground">
          把当前记账日期的账单导出成一个 HTML 文件，样式排版和手机报告
          页面完全一样，双击用浏览器打开就能看，不需要开 Moect。</span>
      </div>
    </section>

    <section className="settings-card space-y-3">
      <h3 className="font-semibold">特码、平码与结算数量</h3>
      <p className="text-xs text-muted-foreground">
        特价设置对应特码，每地区 1 个。平价设置对应平码，每地区可设多个（默认 6 个位置）。
        香港、澳门分开设置，每个有自己的数量（可负数，默认 1）。
        账单按地区标注特码和平码，套餐展开后可查看各号码。修改数量会立即重算最终结算账单。</p>
      <div className="space-y-2">
        <label className="text-sm text-muted-foreground">
          特价/平价接口地址（返回 macau / hong_kong 的 issue、date、numbers、special）</label>
        <div className="flex flex-wrap gap-2">
          <Input className="flex-1 min-w-56" placeholder="https://…"
            value={form.special_api_url || ''}
            onChange={e => set('special_api_url', e.target.value)}
            onBlur={() => void save({special_api_url: form.special_api_url || ''})}/>
          <Button size="sm" disabled={busy === 'special-api'}
            onClick={async () => {
              const result = await run('special-api',
                'bookkeeping_refresh_special_api',
                {url: form.special_api_url || ''})
              if (result?.state?.settings) {
                setForm({...result.state.settings})
                const regions = result.result?.regions || {}
                const desc = Object.entries(regions).map(([region, info]: any) =>
                  `${REGION_LABEL[region]} 第${info.issue || '?'}期 ${info.date || ''}`
                  + ` 特价「${info.special}」平价 ${info.numbers.join('、')}`).join('；')
                toast.success('特价/平价已刷新', {description: desc})
              }
            }}>立即刷新特价/平价</Button>
        </div>
        {form.special_api_info && Object.keys(form.special_api_info).length > 0 &&
          <p className="text-xs text-muted-foreground">
            上次刷新：{Object.entries(form.special_api_info)
              .map(([region, info]: any) =>
                `${REGION_LABEL[region]} 第${info.issue || '?'}期（${info.date || ''}）`
                + `特价「${info.special}」平价 ${info.numbers.join('、')}`)
              .join('；')}</p>}
      </div>
      {(['hk', 'mo'] as const).map(region => {
        const entries = (form.special_products || [])
          .filter((e: any) => e.region === region)
        const special = entries.find((e: any) => e.kind !== 'flat')
        const flats = entries.filter((e: any) => e.kind === 'flat')
        const flatSlots = [...flats,
          ...Array.from({length: Math.max(0, 6 - flats.length)},
            () => ({product_id: '', region, kind: 'flat', qty: 1}))]
        const row = (entry: any, kind: string, index: number) =>
          <div key={kind + index} className="flex flex-wrap items-center gap-2">
            <span className={`text-xs px-2 py-1 rounded font-medium ${kind === 'special'
              ? 'bg-[#fff3e0] text-[#d97c06] dark:bg-[#d97c06]/20'
              : 'bg-black/[0.05] text-muted-foreground dark:bg-white/[0.08]'}`}>
              {kind === 'special' ? '特价（特码）' : `平价${index + 1}（平码）`}</span>
            <select className={`${selectCls} !w-44 !mt-0`} value={entry?.product_id || ''}
              aria-label={kind === 'special' ? '特价（特码）' : '平价（平码）'}
              onChange={e => setSpecialEntry(region, kind, index,
                {product_id: e.target.value})}>
              <option value="">无（不设置）</option>
              {products.map((prod: any) =>
                <option key={prod.id} value={prod.id}>
                  {prod.name}{prod.kind === 'package' ? '（套餐）' : ''}</option>)}
            </select>
            <span className="text-sm text-muted-foreground">数量</span>
            <Button size="sm" variant="outline"
              onClick={() => setSpecialEntry(region, kind, index,
                {qty: Number(entry?.qty || 1) - 1})}>−</Button>
            <Input className="w-20 text-center" type="number"
              value={entry?.qty ?? 1} aria-label="数量"
              onChange={e => setSpecialLocal(region, kind, index,
                {qty: e.target.value})}
              onBlur={() => setSpecialEntry(region, kind, index,
                {qty: Number(entry?.qty) || 0})}/>
            <Button size="sm" variant="outline"
              onClick={() => setSpecialEntry(region, kind, index,
                {qty: Number(entry?.qty || 1) + 1})}>＋</Button>
            {kind === 'flat' && entry?.product_id &&
              <button type="button" className="text-xs text-[#fa5151] px-1"
                onClick={() => setSpecialEntry(region, kind, index,
                  {product_id: ''})}>清除</button>}
          </div>
        return <div key={region} className="space-y-2">
          <h4 className="text-sm font-semibold pt-1">{REGION_LABEL[region]}</h4>
          {row(special, 'special', 0)}
          {flatSlots.map((entry: any, index: number) => row(entry, 'flat', index))}
          <Button size="sm" variant="ghost" className="text-xs"
            onClick={() => saveSpecials([...(form.special_products || []),
              {product_id: '', region, kind: 'flat', qty: 1}])}>
            ＋ 再加一个平码</Button>
        </div>
      })}
    </section>

    <section className="settings-card space-y-3">
      <h3 className="font-semibold">当前记账日期</h3>
      <p className="text-xs text-muted-foreground">
        总账单和客户/供应商列表统计这一天；账单按聊天消息的日期归属，切换日期即可看那天的账。</p>
      <div className="flex items-center gap-2">
        <Button size="sm" variant="outline" onClick={() => shiftDay(-1)}>
          <ChevronLeft className="w-4 h-4"/></Button>
        <Input className="w-40" type="date" value={form.bookkeeping_date}
          onChange={e => { set('bookkeeping_date', e.target.value)
            void save({bookkeeping_date: e.target.value}) }}/>
        <Button size="sm" variant="outline" onClick={() => shiftDay(1)}>
          <ChevronRight className="w-4 h-4"/></Button>
        {form.bookkeeping_date !== todayStr &&
          <Button size="sm" variant="ghost"
            onClick={() => { set('bookkeeping_date', todayStr)
              void save({bookkeeping_date: todayStr}) }}>回到今天</Button>}
        <span className="text-sm text-muted-foreground">
          {form.bookkeeping_date === todayStr ? '今天' : ''}</span>
      </div>
      <div className="flex flex-wrap gap-2 pt-1">
        <Button size="sm" variant="outline" onClick={() => void reload()}>刷新记账数据</Button>
        <span className="text-xs text-muted-foreground self-center">
          产品设置在左侧菜单；AI 对账/分析在「总账单」页下方。</span>
      </div>
    </section>

    <section className="settings-card space-y-4">
      <h3 className="font-semibold">提示词设置</h3>
      <p className="text-xs text-muted-foreground">
        下面是当前生效的默认提示词，可直接修改后保存；产品列表、记账日期、账单数据等
        动态内容会在发送时自动拼在提示词后面，不用写在这里。改坏了可恢复默认。</p>
      {([['prompt_recognition', 'recognition', '识别提示词（客户 AI 识别账单时用）'],
         ['prompt_ai_chat', 'ai_chat', '对账/分析提示词（总账单 AI 聊天时用）']] as const)
        .map(([key, defKey, label]) =>
        <div key={key}>
          <div className="flex items-center gap-2 mb-1">
            <span className="text-sm font-medium">{label}</span>
            {form[key]
              ? <span className="text-[11px] px-1.5 py-0.5 rounded bg-[#fff3e0] text-[#d97c06]">已修改</span>
              : <span className="text-[11px] px-1.5 py-0.5 rounded bg-black/[0.05] text-muted-foreground">默认</span>}
            <Button size="sm" variant="ghost" className="ml-auto h-7 text-xs"
              disabled={!form[key]}
              onClick={() => { set(key, ''); void save({[key]: ''}) }}>恢复默认</Button>
          </div>
          <textarea className="w-full rounded-lg border border-black/[0.08] dark:border-white/[0.1] bg-transparent p-2 text-[13px] leading-relaxed"
            rows={key === 'prompt_recognition' ? 12 : 6}
            value={form[key] || data?.default_prompts?.[defKey] || ''}
            onChange={e => set(key, e.target.value)}/>
        </div>)}
      <Button size="sm" disabled={busy === 'settings'}
        onClick={() => void save()}>保存提示词</Button>
    </section>

    <section className="settings-card space-y-3">
      <h3 className="font-semibold">定时解析与清理</h3>
      <p className="text-xs text-muted-foreground">
        每天晚上 21:30 自动同步所有会话消息，解析全部客户和供应商消息出账；
        每天凌晨 03:00 自动清掉 Moect 本地保存的聊天记录和全部账单
        （客户/供应商、产品和设置保留）。Moect 没开着的那天不会补跑。
        解析会把聊天文本和图片发送到上面配置的模型接口。</p>
      <label className="flex items-center gap-2 text-sm cursor-pointer">
        <input type="checkbox" checked={form.auto_parse_enabled !== false}
          onChange={e => { set('auto_parse_enabled', e.target.checked)
            void save({auto_parse_enabled: e.target.checked}) }}/>
        每天 21:30 自动解析出账
        <span className="text-xs text-muted-foreground">
          {data?.schedule?.next_parse_at
            ? `下次 ${data.schedule.next_parse_at}` : '已关闭'}
          {data?.schedule?.last_auto_parse_at
            ? ` · 上次 ${data.schedule.last_auto_parse_at} ${data.schedule.last_auto_parse_result || ''}` : ''}
        </span>
      </label>
      <label className="flex items-center gap-2 text-sm cursor-pointer">
        <input type="checkbox" checked={form.auto_clear_enabled !== false}
          onChange={e => { set('auto_clear_enabled', e.target.checked)
            void save({auto_clear_enabled: e.target.checked}) }}/>
        每天 03:00 自动清理聊天记录和账
        <span className="text-xs text-muted-foreground">
          {data?.schedule?.next_clear_at
            ? `下次 ${data.schedule.next_clear_at}` : '已关闭'}
          {data?.schedule?.last_auto_clear_at
            ? ` · 上次 ${data.schedule.last_auto_clear_at} ${data.schedule.last_auto_clear_result || ''}` : ''}
        </span>
      </label>
      <div className="flex flex-wrap items-center gap-2 pt-1">
        <Button size="sm" disabled={busy === 'parse-all'
            || (data?.analyze_jobs || []).some((j: any) =>
              j.status === 'running' && j.kind === 'parse_all')}
          onClick={() => void parseNow()}>
          <Bot/>{busy === 'parse-all' || (data?.analyze_jobs || []).some((j: any) => j.status === 'running' && j.kind === 'parse_all') ? '同步并解析中…' : '立即解析出账'}</Button>
        <span className="text-xs text-muted-foreground">
          立即同步所有会话消息；解析前先清掉客户/供应商当天旧账、列表重置为未识别（金额清零），再全量识别当天消息（每批10条并发），识别后自动 AI 配对，失败也不残留旧金额。</span>
        <Button size="sm" variant="outline" disabled={busy === 'parse-all'
            || (data?.analyze_jobs || []).some((j: any) =>
              j.status === 'running' && j.kind === 'parse_all')}
          onClick={() => void parseNow(true)}>重新解析全部</Button>
        <Button size="sm" variant="outline" disabled={busy === 'ai-pair'}
          onClick={async () => {
            const result = await run('ai-pair', 'bookkeeping_ai_pair')
            if (result) toast.success(
              `AI配对完成：新配对 ${result.pairing_result?.paired ?? 0} 笔，` +
              `不一致待复查 ${result.pairing_result?.mismatch ?? 0} 笔，` +
              `供应商无原单 ${result.pairing_result?.unmatched ?? 0} 笔`)
          }}>
          {busy === 'ai-pair' ? 'AI配对中…' : 'AI配对'}</Button>
        {data?.pairing?.status === 'failed' &&
          <span className="text-xs text-[#c62828]">
            上次AI配对失败：{data.pairing.error}（账已保留，可重试）</span>}
      </div>
    </section>

    <section className="settings-card space-y-3">
      <h3 className="font-semibold">服务器自动运行</h3>
      <p className="text-xs text-muted-foreground">
        部署在 Windows 服务器上用：到设定时间自动打开桌面微信、点击「登录」，
        你在手机上确认登录后，自动同步聊天记录、识别出账、生成报告，
        最后关闭微信。手机确认必须你本人点，Moect 只等待，
        不保存任何账号密码。开启后上面的 21:30 定时解析自动停用
        （本流程已包含同步识别，避免重复识别）。
        服务器必须保持桌面登录且不锁屏（远程桌面断开时不要锁屏），
        否则点不了微信的登录按钮。首次使用请先在服务器上手动登录一次微信、
        在 Moect 里连接好账号。</p>
      {data?.server_auto && !data.server_auto.platform_supported &&
        <p className="text-xs text-[#c62828]">
          当前系统不是 Windows，自动打开微信/点击登录不可用，
          本区块只能在 Windows 服务器上生效。</p>}
      <label className="flex items-center gap-2 text-sm cursor-pointer">
        <input type="checkbox" checked={!!form.server_auto_enabled}
          onChange={e => { set('server_auto_enabled', e.target.checked)
            void save({server_auto_enabled: e.target.checked}) }}/>
        开启服务器自动运行
        <span className="text-xs text-muted-foreground">
          {data?.server_auto?.next_run_at
            ? `下次 ${data.server_auto.next_run_at}` : '已关闭'}
        </span>
      </label>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label className="block text-sm">
          <span className="text-muted-foreground">每天运行时间（可多个，逗号分隔）</span>
          <Input className="mt-1" placeholder="21:30"
            value={Array.isArray(form.server_auto_times)
              ? form.server_auto_times.join(', ')
              : (form.server_auto_times || '')}
            onChange={e => set('server_auto_times', e.target.value)}
            onBlur={() => void save({
              server_auto_times: form.server_auto_times})}/></label>
        <label className="block text-sm">
          <span className="text-muted-foreground">等待手机确认超时（分钟）</span>
          <Input className="mt-1" type="number" min={1} max={120}
            value={form.server_auto_confirm_timeout_minutes ?? 10}
            onChange={e => set('server_auto_confirm_timeout_minutes',
              e.target.value)}
            onBlur={() => void save({
              server_auto_confirm_timeout_minutes:
                Number(form.server_auto_confirm_timeout_minutes) || 10})}/></label>
        <label className="block text-sm sm:col-span-2">
          <span className="text-muted-foreground">
            微信程序路径（留空自动检测
            {data?.server_auto?.detected_wechat_path
              ? `，已检测到 ${data.server_auto.detected_wechat_path}`
              : '，尚未检测到'}）</span>
          <Input className="mt-1"
            placeholder="如 C:\Program Files\Tencent\Weixin\Weixin.exe"
            value={form.server_auto_wechat_path || ''}
            onChange={e => set('server_auto_wechat_path', e.target.value)}
            onBlur={() => void save({
              server_auto_wechat_path: form.server_auto_wechat_path || ''})}/></label>
        <label className="block text-sm sm:col-span-2">
          <span className="text-muted-foreground">
            报告 HTML 导出目录（勾选下面导出时用，留空用导出位置的账单文件夹）</span>
          <Input className="mt-1" placeholder="如 D:\Moect报告"
            value={form.server_auto_export_dir || ''}
            onChange={e => set('server_auto_export_dir', e.target.value)}
            onBlur={() => void save({
              server_auto_export_dir: form.server_auto_export_dir || ''})}/></label>
      </div>
      <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
        <label className="flex items-center gap-1.5 cursor-pointer">
          <input type="checkbox"
            checked={form.server_auto_close_wechat !== false}
            onChange={e => { set('server_auto_close_wechat', e.target.checked)
              void save({server_auto_close_wechat: e.target.checked}) }}/>
          完成后关闭微信</label>
        <label className="flex items-center gap-1.5 cursor-pointer">
          <input type="checkbox" checked={!!form.server_auto_export_html}
            onChange={e => { set('server_auto_export_html', e.target.checked)
              void save({server_auto_export_html: e.target.checked}) }}/>
          导出报告 HTML 到指定目录</label>
        <label className="flex items-center gap-1.5 cursor-pointer">
          <input type="checkbox" checked={!!form.server_auto_start_on_boot}
            onChange={e => { set('server_auto_start_on_boot', e.target.checked)
              void save({server_auto_start_on_boot: e.target.checked}) }}/>
          开机自启 Moect（当前用户登录时）</label>
      </div>
      <div className="flex flex-wrap items-center gap-2 pt-1">
        <Button size="sm" disabled={busy === 'server-auto'
            || data?.server_auto?.running}
          onClick={async () => {
            const result = await run('server-auto',
              'bookkeeping_server_auto_run', {})
            if (result) toast.info(result.already_running
              ? '服务器自动运行正在进行中…'
              : '已在后台运行：打开微信→点击登录→等手机确认→同步识别→报告→关闭微信，可切换菜单')
          }}>
          {data?.server_auto?.running ? '自动运行中…' : '立即运行一次'}</Button>
        <span className="text-xs text-muted-foreground">
          手动跑一遍全流程，手机上记得确认登录。</span>
      </div>
      {data?.server_auto?.steps?.length > 0 &&
        <div className="text-sm space-y-1 pt-1">
          <p className="text-xs text-muted-foreground">
            {data.server_auto.running
              ? `运行中（${data.server_auto.started_at} 开始）`
              : `上次运行 ${data.server_auto.finished_at || data.server_auto.started_at || ''}`}
            {data.server_auto.last_result
              ? ` · ${data.server_auto.last_result}` : ''}
            {data.server_auto.report_path
              ? ` · 报告 ${data.server_auto.report_path}` : ''}</p>
          {data.server_auto.steps.map((step: any) =>
            <p key={step.step} className="flex flex-wrap gap-x-2">
              <span>{step.status === 'done' ? '✅'
                : step.status === 'failed' ? '❌'
                : step.status === 'running' ? '⏳'
                : step.status === 'skipped' ? '➖' : '·'}</span>
              <span className="font-medium">{step.label}</span>
              {step.at && <span className="text-xs text-muted-foreground self-center">{step.at}</span>}
              {step.detail &&
                <span className="text-xs text-muted-foreground self-center">{step.detail}</span>}
            </p>)}
          {data.server_auto.last_error &&
            <p className="text-xs text-[#c62828]">
              {data.server_auto.last_error}</p>}
        </div>}
    </section>

    <section className="settings-card space-y-3">
      <h3 className="font-semibold">清理聊天记录和账</h3>
      <p className="text-xs text-muted-foreground">
        删除 Moect 本地数据库里保存的全部聊天记录（解密快照、聊天图片缓存）
        和全部账单，客户/供应商会话、产品套餐和 AI 设置保留，
        会话列表重置为未识别状态、金额清零。
        清理后重新同步也只看清理之后的新消息。微信原始数据与已导出的文件
        不受影响。清理后无法恢复。</p>
      <Button size="sm" variant="destructive" disabled={busy === 'clear-all'}
        onClick={() => setConfirmClear(true)}>
        {busy === 'clear-all' ? '清理中…' : '清理聊天记录和账'}</Button>
      <Dialog open={confirmClear} onOpenChange={setConfirmClear}>
        <DialogContent>
          <DialogTitle>清理聊天记录和账？</DialogTitle>
          <p className="text-sm text-muted-foreground">
            Moect 本地保存的全部聊天记录和全部账单都会被删除，无法恢复。
            客户/供应商会话、产品套餐和 AI 设置保留，微信原始数据不会被删除。</p>
          <div className="flex justify-end gap-2 mt-4">
            <Button size="sm" variant="ghost"
              onClick={() => setConfirmClear(false)}>取消</Button>
            <Button size="sm" variant="destructive" disabled={busy === 'clear-all'}
              onClick={async () => {
                const result = await run('clear-all', 'bookkeeping_clear_all')
                setConfirmClear(false)
                if (result) {
                  await reload()
                  toast.success('已清理聊天记录和账',
                    {description: `删除账单 ${result.removed?.bills ?? 0} 笔及 ${result.removed?.storage_files ?? 0} 个本地聊天文件，保留客户/供应商 ${result.removed?.contacts_kept ?? 0} 个`})
                }
              }}>确认清理</Button>
          </div>
        </DialogContent>
      </Dialog>
    </section>
  </div>
}


/** 对不上的账: one inbox for every reconciliation discrepancy —
 *  same-image recognition mismatch, customer bill not forwarded,
 *  supplier forward without original, ambiguous ownership. */
export function MismatchPage() {
  const {data, busy, run} = useBookkeeping()
  const [filter, setFilter] = useState('all')
  const [showIgnored, setShowIgnored] = useState(false)
  const day = data?.settings?.bookkeeping_date
  const symbol = data?.settings?.currency_symbol || '¥'
  const bills = (data?.bills || []).filter((b: any) =>
    b.date === day && !b.void && !b.dup_suppressed)
  const byId = Object.fromEntries(bills.map((b: any) => [b.id, b]))
  const amount = (b: any) => b.plain_total ?? b.total ?? 0
  const itemsAmount = (items: any[]) =>
    (items || []).reduce((sum, i) => sum + (i.amount || 0), 0)

  const entries = useMemo(() => {
    const list: any[] = []
    for (const bill of bills) {
      if (bill.role === 'supplier' && bill.recognition_mismatch
          && byId[bill.matched_customer_bill_id]) {
        const customer = byId[bill.matched_customer_bill_id]
        list.push({type: 'mismatch', severity: 5, bill, customer,
          diff: Math.abs(amount(customer) - amount(bill))})
      } else if (bill.role === 'supplier' && bill.match_status === 'ambiguous') {
        list.push({type: 'ambiguous', severity: 3, bill, diff: 0})
      } else if (bill.role === 'supplier'
          && (bill.match_status === 'unmatched' || bill.difference_approved)) {
        list.push({type: 'unmatched', severity: 2, bill, diff: 0})
      } else if (bill.role === 'customer' && bill.forward_status === 'missing'
          && (bill.items?.length || bill.issues?.length)) {
        list.push({type: 'missing', severity: 3, bill, diff: amount(bill)})
      }
    }
    return list.sort((a, b) => b.severity - a.severity || b.diff - a.diff
      || String(a.bill.source_time).localeCompare(String(b.bill.source_time)))
  }, [data])
  const active = entries.filter(e => showIgnored || !e.bill.mismatch_ignored)
  const visible = filter === 'all' ? active
    : active.filter(e => e.type === filter)
  const countOf = (type: string) => type === 'all' ? active.length
    : active.filter(e => e.type === type).length
  const customerTotal = bills.filter((b: any) => b.role === 'customer')
    .reduce((sum: number, b: any) => sum + amount(b), 0)
  const supplierTotal = bills.filter((b: any) => b.role === 'supplier')
    .reduce((sum: number, b: any) => sum + amount(b), 0)
  const diff = customerTotal - supplierTotal
  const approvable = entries.filter(e => e.type !== 'mismatch'
    && !e.bill.difference_approved && !e.bill.mismatch_ignored)
  const approveAll = async () => {
    if (!window.confirm(`认可全部 ${approvable.length} 笔对不上的账并补差抹平？`))
      return
    for (const entry of approvable)
      await run('approve-' + entry.bill.id,
        'bookkeeping_approve_difference', {id: entry.bill.id})
    toast.success('已全部认可补差')
  }
  const chips: [string, string][] = [['all', '全部'],
    ['mismatch', '识别不一致待复查'], ['missing', '客户没转发'],
    ['unmatched', '供应商无原单'], ['ambiguous', '归属待确认']]
  const badge: Record<string, [string, string]> = {
    mismatch: ['账有问题，需要复查', 'bg-[#fdecec] text-[#c62828] dark:bg-[#c62828]/20 dark:text-[#ef9a9a]'],
    missing: ['客户账没转发给供应商', 'bg-[#fff3e0] text-[#d97c06] dark:bg-[#d97c06]/20'],
    unmatched: ['供应商找不到客户原单', 'bg-[#fff8e1] text-[#8a6d00] dark:bg-[#8a6d00]/20 dark:text-[#ffd54f]'],
    ambiguous: ['多个客户有相同原单', 'bg-[#f3e8fd] text-[#7b1fa2] dark:bg-[#7b1fa2]/20 dark:text-[#ce93d8]'],
  }
  const original = (bill: any) => bill.source_kind === 'image'
    && bill.session && bill.source_message_ids?.[0] ? (() => {
      const [shard, localId, serverId] =
        String(bill.source_message_ids[0]).split(':')
      return <LocalMediaPreview hint={{scope: bill.scope || data?.scope,
        session: bill.session, shard: Number(shard),
        local_id: Number(localId), server_id: serverId, kind: 'image'}}/>
    })() : bill.source_text
      ? <p className="text-sm whitespace-pre-wrap break-words rounded-lg
          bg-black/[0.03] dark:bg-white/[0.05] px-3 py-2">{bill.source_text}</p>
      : null
  const itemRows = (items: any[], other: any[]) => {
    const otherMap = new Map((other || []).map((i: any) =>
      [i.name, i.unit_price ?? i.amount]))
    if (!items?.length) return <p className="text-sm text-muted-foreground py-1">（没识别出账）</p>
    return items.map((item: any, index: number) => {
      const price = item.unit_price ?? item.amount
      const differs = !otherMap.has(item.name) || otherMap.get(item.name) !== price
      return <div key={index} className={`flex items-baseline gap-3 px-2 py-1 rounded text-sm
          ${differs ? 'bg-[#fdecec] dark:bg-[#c62828]/15 font-medium' : ''}`}>
        <span className="flex-1 truncate">{item.name}</span>
        <span className="text-muted-foreground text-[13px]">
          {item.count > 1 ? `×${item.count}` : ''}</span>
        <span className="w-20 text-right">{money(item.amount, symbol)}</span>
      </div>
    })
  }
  const act = async (key: string, action: string, payload: any, done: string) => {
    const result = await run(key, action, payload)
    if (result) toast.success(done)
  }

  return <div className="page-shell">
    <header className="page-heading"><h2>对不上的账</h2>
      <p className="text-sm text-muted-foreground mt-1">
        先看客户总数和供应商总数的差值。客户通过额外渠道报的账你报给了供应商，
        供应商账就会多出来——这类对不上的账点「认可并补差」，系统在客户这边
        补一笔差值账，差值逐笔缩小直到全部抹平。同一张图/同一文本两边
        识别不一致的账会自动 AI 复查定版并标记「AI已复查修正」；这里只作查看和兜底。
      </p><DateSwitcher day={day} run={run}/>
      <div className="flex flex-wrap items-center gap-2 mt-2">
        <Button size="sm" variant="outline" disabled={busy === 'ai-pair'}
          onClick={async () => {
            const result = await run('ai-pair', 'bookkeeping_ai_pair')
            if (result) toast.success(
              `AI配对完成：新配对 ${result.pairing_result?.paired ?? 0} 笔，` +
              `不一致待复查 ${result.pairing_result?.mismatch ?? 0} 笔，` +
              `供应商无原单 ${result.pairing_result?.unmatched ?? 0} 笔`)
          }}>
          {busy === 'ai-pair' ? 'AI配对中…' : 'AI配对'}</Button>
        {data?.pairing?.status === 'failed'
          ? <span className="text-xs text-[#c62828]">
              上次AI配对失败：{data.pairing.error}（账已保留，可重试）</span>
          : data?.pairing?.at
            ? <span className="text-xs text-muted-foreground">
                上次AI配对新配对 {data.pairing.paired ?? 0} 笔</span>
            : null}
      </div></header>
    <section className="settings-card mb-3">
      <div className="flex flex-wrap items-center gap-x-8 gap-y-3">
        <div><div className="text-xs text-muted-foreground">客户总数</div>
          <div className="text-2xl font-semibold">{money(customerTotal, symbol)}</div></div>
        <div className="text-xl text-muted-foreground">−</div>
        <div><div className="text-xs text-muted-foreground">供应商总数</div>
          <div className="text-2xl font-semibold">{money(supplierTotal, symbol)}</div></div>
        <div className="text-xl text-muted-foreground">=</div>
        <div><div className="text-xs text-muted-foreground">差值</div>
          <div className={`text-2xl font-semibold ${diff === 0
            ? 'text-[#067647]' : 'text-[#c62828]'}`}>
            {diff === 0 ? '已抹平 🎉' : money(diff, symbol)}</div></div>
        {diff !== 0 && <p className="text-sm text-muted-foreground">
          {diff < 0 ? '供应商账比客户账多' : '客户账比供应商账多'}
          {money(Math.abs(diff), symbol)}，
          认可下面对不上的账即可逐笔补差抹平</p>}
        {!!approvable.length && <Button size="sm" className="ml-auto"
          disabled={!!busy} onClick={() => void approveAll()}>
          全部认可补差（{approvable.length} 笔）</Button>}
      </div>
    </section>
    <div className="flex flex-wrap items-center gap-2 mb-3">
      {chips.map(([value, label]) =>
        <Button key={value} size="sm"
          variant={filter === value ? 'default' : 'outline'}
          onClick={() => setFilter(value)}>{label} {countOf(value)}</Button>)}
      <label className="ml-auto flex items-center gap-1.5 text-sm
        text-muted-foreground cursor-pointer">
        <input type="checkbox" checked={showIgnored}
          onChange={e => setShowIgnored(e.target.checked)}/>显示已忽略</label>
    </div>
    {!visible.length
      ? <section className="settings-card !py-10 text-center">
          <p className="text-3xl mb-2">🎉</p>
          <p className="font-medium">这一天客户账和供应商账全部对上了</p>
          <p className="text-sm text-muted-foreground mt-1">
            新出现对不上的账会自动汇总到这里。</p>
        </section>
      : visible.map((entry: any) => {
        const bill = entry.bill
        const [label, cls] = badge[entry.type]
        return <section key={entry.type + bill.id}
          className={`settings-card mb-3 ${bill.mismatch_ignored ? 'opacity-60' : ''}`}>
          <div className="flex flex-wrap items-center gap-2 mb-2">
            <span className={`text-[11px] px-1.5 py-0.5 rounded ${cls}`}>{label}</span>
            <span className="text-sm font-medium">
              {entry.customer
                ? `${entry.customer.display} → ${bill.display}`
                : `${bill.display}（${ROLE_LABEL[bill.role as BkRole]}）`}
            </span>
            <span className="text-xs text-muted-foreground">
              {REGION_LABEL[bill.region] || ''} · {bill.source_time || bill.date}</span>
            {entry.diff > 0 && <span className="ml-auto font-semibold text-[#c62828]">
              差 {money(entry.diff, symbol)}</span>}
          </div>
          {entry.type === 'mismatch' && <>
            <div className="grid sm:grid-cols-2 gap-3">
              <div className="rounded-lg border border-black/[0.06]
                dark:border-white/[0.08] p-2">
                <p className="text-xs text-muted-foreground px-2 pb-1">
                  客户账 · 模型1 · 合计 {money(amount(entry.customer), symbol)}</p>
                {itemRows(entry.customer.items, bill.items || [])}
                <div className="mt-2">{original(entry.customer)}</div>
              </div>
              <div className="rounded-lg border border-black/[0.06]
                dark:border-white/[0.08] p-2">
                <p className="text-xs text-muted-foreground px-2 pb-1">
                  供应商账 · 模型2 · 合计 {money(amount(bill), symbol)}</p>
                {itemRows(bill.items || [], entry.customer.items)}
                <div className="mt-2">{original(bill)}</div>
              </div>
            </div>
            {bill.pair_difference &&
              <p className="text-sm text-[#c62828] mt-2">
                差异：{bill.pair_difference}</p>}
            {bill.review_error &&
              <p className="text-sm text-[#d97c06] mt-1">{bill.review_error}</p>}
            {bill.adjudication_suggestion &&
              <div className="rounded-lg border border-[#7b1fa2]/30 p-2 mt-3 max-w-md">
                <p className="text-xs text-muted-foreground px-2 pb-1">
                  AI 仔细重识别结果（仅供参考，确认后才应用）· 合计 {money(
                    itemsAmount(bill.adjudication_suggestion.items || []), symbol)}</p>
                {itemRows(bill.adjudication_suggestion.items || [],
                  entry.customer.items)}
                <Button size="sm" className="mt-2" disabled={!!busy}
                  onClick={() => void act('apply-adj-' + bill.id,
                    'bookkeeping_apply_adjudication', {id: bill.id},
                    '已采用重识别结果，两边账单已更新')}>
                  采用重识别结果</Button>
              </div>}
            <div className="flex flex-wrap gap-2 mt-3">
              <Button size="sm" disabled={!!busy}
                onClick={() => void act('adj-' + bill.id,
                  'bookkeeping_adjudicate_pair', {id: bill.id},
                  'AI已复查修正，两边账单已定版')}>
                {busy === 'adj-' + bill.id ? 'AI复查中…' : 'AI复查修正'}</Button>
              <Button size="sm" variant="outline" disabled={!!busy}
                onClick={() => void act('res-' + bill.id,
                  'bookkeeping_resolve_mismatch',
                  {id: bill.id, side: 'customer'}, '已以客户账为准')}>
                以客户为准</Button>
              <Button size="sm" variant="outline" disabled={!!busy}
                onClick={() => void act('res2-' + bill.id,
                  'bookkeeping_resolve_mismatch',
                  {id: bill.id, side: 'supplier'}, '已以供应商账为准')}>
                以供应商为准</Button>
            </div>
          </>}
          {entry.type !== 'mismatch' && <>
            <div className="max-w-md">{original(bill)}</div>
            <div className="mt-2 max-w-md">
              {itemRows(bill.items || [], bill.items || [])}
              <div className="flex px-2 py-1 text-sm font-semibold">
                <span className="flex-1">合计</span>
                <span>{money(amount(bill), symbol)}</span></div>
            </div>
            {entry.type === 'missing' && <p className="text-sm text-muted-foreground mt-2">
              这笔客户账还没在供应商会话里找到对应转发：可能还没转发、
              转发了但还没识别供应商会话，或转发时改了内容。</p>}
            {entry.type === 'ambiguous' && <p className="text-sm mt-2">
              候选客户：{(bill.match_candidates || [])
                .map((c: any) => `${c.display} ${c.time}`).join('、')}</p>}
            {(entry.type === 'unmatched' || entry.type === 'ambiguous') &&
              <label className="block text-sm mt-3 max-w-md">
                人工确认对应客户原单
                <select className="block w-full mt-2 rounded border p-2 bg-background"
                  value="" disabled={!!busy} onChange={event => {
                    const id = event.target.value
                    const customer = bills.find((b: any) => b.id === id)
                    if (customer && window.confirm(
                        `确认对应客户 ${customer.display} 的原单？`))
                      void act('match-' + bill.id, 'bookkeeping_match_forward',
                        {id: bill.id, customer_bill_id: id}, '已确认对应原单')
                  }}>
                  <option value="">选择核实后的客户原单</option>
                  {bills.filter((b: any) => b.role === 'customer'
                      && b.forward_status === 'missing'
                      && (b.source_time || b.date) <= (bill.source_time || bill.date))
                    .map((b: any) => <option value={b.id} key={b.id}>
                      {b.display} · {b.source_time || b.date} · {money(amount(b), symbol)}
                    </option>)}
                </select></label>}
          </>}
          <div className="flex flex-wrap gap-2 mt-3">
            {(bill.difference_approved
              ? <><span className="text-sm text-[#067647] self-center">
                  ✓ 已认可补差，差值已补上</span>
                <Button size="sm" variant="outline" disabled={!!busy}
                  onClick={() => void act('unapprove-' + bill.id,
                    'bookkeeping_unapprove_difference', {id: bill.id},
                    '已撤销认可补差')}>撤销认可</Button></>
              : <Button size="sm" disabled={!!busy}
                  onClick={() => void act('approve-' + bill.id,
                    'bookkeeping_approve_difference', {id: bill.id},
                    '已认可，差值已补上')}>
                  {busy === 'approve-' + bill.id ? '补差中…' : '认可并补差'}</Button>)}
            <Button size="sm" variant="ghost" disabled={!!busy}
              onClick={() => void act('ign-' + bill.id,
                'bookkeeping_ignore_mismatch',
                {id: bill.id, ignored: !bill.mismatch_ignored},
                bill.mismatch_ignored ? '已恢复显示' : '已忽略这笔')}>
              {bill.mismatch_ignored ? '恢复' : '忽略这笔'}</Button>
          </div>
        </section>
      })}
  </div>
}

/** 纠正页: bills that may be mis-recognised, one by one. Left list,
 *  right editor; saving or confirming advances to the next bill. */
export function CorrectionPage() {
  const {data, busy, run} = useBookkeeping()
  const [filter, setFilter] = useState('all')
  const [selectedId, setSelectedId] = useState('')
  const [handled, setHandled] = useState(0)
  const [draft, setDraft] = useState<any[]>([])
  const [draftRegion, setDraftRegion] = useState('mo')
  const [suppText, setSuppText] = useState('')
  const [showSupp, setShowSupp] = useState(false)
  const symbol = data?.settings?.currency_symbol || '¥'
  const products = data?.products || []
  const bills = (data?.bills || []).filter((b: any) => !b.void)

  const candidates = useMemo(() => {
    return bills.filter((b: any) => !b.confirmed).map((bill: any) => {
      const reasons: {type: string, label: string, severity: number}[] = []
      if (bill.recognition_mismatch)
        reasons.push({type: 'mismatch', severity: 5,
          label: '同图/同文两边识别不一致，账有问题，需要复查' +
            (bill.pair_difference ? `：${bill.pair_difference}` : '')})
      for (const issue of bill.issues || []) {
        const label = issue.reason || `待核对：${issue.label || ''}`
        reasons.push({type: /价格|报价/.test(label) ? 'price' : 'issue',
          severity: 3, label})
      }
      for (const item of bill.items || []) {
        if (!item.problem) continue
        const type = item.unit_price == null ? 'missing'
          : /价格|报价/.test(item.problem) ? 'price' : 'issue'
        reasons.push({type, severity: 3,
          label: `「${item.name}」${item.problem}`})
      }
      if (bill.dup_suppressed)
        reasons.push({type: 'dup', severity: 2,
          label: '与该联系人另一笔账完全相同，已只记一笔'})
      if (!bill.region)
        reasons.push({type: 'issue', severity: 2, label: '未标记地区'})
      if (!bill.items?.length && !bill.issues?.length)
        reasons.push({type: 'issue', severity: 2, label: '没有识别出任何产品'})
      return {bill, reasons,
        severity: Math.max(0, ...reasons.map(r => r.severity))}
    }).filter((c: any) => c.reasons.length)
      .sort((a: any, b: any) => b.severity - a.severity
        || String(b.bill.date).localeCompare(String(a.bill.date)))
  }, [data])

  const visible = filter === 'all' ? candidates
    : candidates.filter((c: any) => c.reasons.some((r: any) => r.type === filter))
  const current = visible.find((c: any) => c.bill.id === selectedId) || visible[0]
  const bill = current?.bill

  useEffect(() => {
    if (!bill) return
    setDraft([
      ...(bill.items || []).map((i: any) => ({
        name: i.name, amount: String(i.unit_price ?? i.amount ?? '')})),
      ...(bill.issues || []).map((issue: any) => ({
        name: issue.label || '', amount: String(issue.amount ?? ''),
        unresolved: true})),
    ])
    setDraftRegion(bill.region || 'mo')
    setSuppText(''); setShowSupp(false)
  }, [bill?.id])

  const advance = (fromId: string, handledIt = true) => {
    const index = visible.findIndex((c: any) => c.bill.id === fromId)
    const next = visible[index + 1] || visible[0]
    setSelectedId(next && next.bill.id !== fromId ? next.bill.id : '')
    if (handledIt) setHandled(h => h + 1)
  }
  const act = async (action: string, payload: any, done: string) => {
    if (!bill) return
    const id = bill.id
    const result = await run('fix-' + id, action, payload)
    if (result) {
      const saved = (result.bills || []).find((item: any) => item.id === id)
      const stillUnresolved = saved && (saved.issues?.length
        || saved.items?.some((item: any) => item.problem))
      toast.success(stillUnresolved
        ? '未处理清楚的项目仍保留在纠错列表' : done)
      advance(id)
    }
  }
  const save = () => act('bookkeeping_edit_bill', {
    id: bill.id, region: draftRegion,
    items: draft.filter(d => d.name.trim()).map(d => ({
      name: d.name.trim(),
      amount: d.amount === '' ? null : Number(d.amount)})),
  }, '已纠正，下一笔')
  const draftTotal = draft.reduce((sum, line) => {
    const product = products.find((p: any) => p.name === line.name.trim())
    if (!product) return sum
    const isFlatQuote = /^(平特|平码)/.test(line.name.trim())
    const count = product?.kind === 'package' && !isFlatQuote
      ? Math.max(1, (product.includes || []).length) : 1
    return sum + count * (Number(line.amount) || 0)
  }, 0)
  const chips: [string, string][] = [['all', '全部'],
    ['mismatch', '识别不一致待复查'], ['issue', '待核对'],
    ['missing', '缺金额'], ['dup', '重复账'], ['price', '报价冲突']]
  const countOf = (type: string) => type === 'all' ? candidates.length
    : candidates.filter((c: any) =>
        c.reasons.some((r: any) => r.type === type)).length

  return <div className="page-shell">
    <header className="page-heading"><h2>纠正</h2>
      <p className="text-sm text-muted-foreground mt-1">
        可能识别有误的账都在这里：双模型识别不一致（排最前）、待核对、缺金额、重复账和报价冲突。
        逐笔核对原消息，改完保存自动跳到下一笔（Ctrl+Enter 也可以保存）；没问题的点「确认无误」。
        {handled > 0 && ` 本次已处理 ${handled} 笔。`}</p></header>
    <div className="flex flex-wrap items-center gap-2 mb-3">
      {chips.map(([value, label]) =>
        <Button key={value} size="sm"
          variant={filter === value ? 'default' : 'outline'}
          onClick={() => { setFilter(value); setSelectedId('') }}>
          {label} {countOf(value)}</Button>)}
      <span className="ml-auto text-sm text-muted-foreground">
        还剩 <b className="text-foreground">{candidates.length}</b> 笔待纠正</span>
    </div>
    {!candidates.length
      ? <section className="settings-card !py-10 text-center">
          <p className="text-3xl mb-2">🎉</p>
          <p className="font-medium">全部纠正完了</p>
          <p className="text-sm text-muted-foreground mt-1">
            没有发现可能识别有误的账。新识别出可疑账时会自动出现在这里。</p>
        </section>
      : !visible.length
      ? <p className="text-sm text-muted-foreground py-8 text-center">
          这一类已经处理完了，看看其他分类。</p>
      : <div className="flex flex-col lg:flex-row gap-4 items-start">
        <div className="w-full lg:w-80 shrink-0 space-y-2 lg:max-h-[calc(100vh-15rem)] lg:overflow-y-auto lg:pr-1">
          {visible.map((c: any) =>
            <button key={c.bill.id} type="button"
              onClick={() => setSelectedId(c.bill.id)}
              className={`w-full text-left rounded-xl border px-3 py-2.5 transition
                ${bill?.id === c.bill.id
                  ? 'border-primary bg-primary/[0.06]'
                  : 'border-black/[0.07] dark:border-white/[0.09] hover:bg-black/[0.02] dark:hover:bg-white/[0.03]'}`}>
              <span className="flex items-center gap-2">
                <BkAvatar name={c.bill.display}
                  url={(data?.contacts || []).find(
                    (x: any) => x.id === c.bill.contact_id)?.avatar_url}
                  className="w-7 h-7"/>
                <span className="flex-1 min-w-0 truncate font-medium text-sm">
                  {c.bill.display}</span>
                <RegionTag region={c.bill.region}/>
                <span className="font-semibold text-sm">
                  {money(c.bill.plain_total, symbol)}</span>
              </span>
              <span className="block text-xs text-muted-foreground mt-1">
                {ROLE_LABEL[c.bill.role as BkRole]} · {c.bill.date}</span>
              <span className={`block text-xs mt-0.5 truncate
                ${c.severity >= 3 ? 'text-[#fa5151]' : 'text-[#d97c06]'}`}>
                {c.reasons[0].label}
                {c.reasons.length > 1 && ` 等 ${c.reasons.length} 处`}</span>
            </button>)}
        </div>
        {bill && <section className="settings-card !py-4 flex-1 min-w-0 w-full"
          onKeyDown={e => {
            if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') void save()
          }}>
          <div className="flex flex-wrap items-center gap-2">
            <BkAvatar name={bill.display}
              url={(data?.contacts || []).find(
                (x: any) => x.id === bill.contact_id)?.avatar_url}
              className="w-9 h-9"/>
            <div className="flex-1 min-w-0">
              <p className="font-medium truncate">{bill.display}
                <span className="text-xs text-muted-foreground ml-2">
                  {ROLE_LABEL[bill.role as BkRole]}</span></p>
              <p className="text-xs text-muted-foreground">{bill.date}</p>
            </div>
            <span className="text-sm text-muted-foreground">
              第 {visible.findIndex((c: any) => c.bill.id === bill.id) + 1}
              /{visible.length} 笔</span>
          </div>
          <div className="mt-3 space-y-1">
            {current.reasons.map((r: any, index: number) =>
              <p key={index} className={`text-sm px-3 py-2 rounded-lg
                ${r.severity >= 3
                  ? 'bg-[#fff1f1] text-[#fa5151] dark:bg-[#fa5151]/10'
                  : 'bg-[#fff8e1] text-[#8a6d00] dark:bg-[#8a6d00]/20 dark:text-[#ffd54f]'}`}>
                ⚠ {r.label}</p>)}
          </div>
          {(bill.source_kind === 'image'
              || (!bill.source_kind && !bill.source_text))
              && bill.session && bill.source_message_ids?.[0] && (() => {
                const [shard, localId, serverId] =
                  String(bill.source_message_ids[0]).split(':')
                return <div className="mt-3">
                  <p className="text-xs text-muted-foreground mb-1">
                    原图（点图放大，对照手写单纠正）</p>
                  <LocalMediaPreview key={bill.id} hint={{
                    scope: data?.scope, session: bill.session,
                    shard: Number(shard), local_id: Number(localId),
                    server_id: serverId, kind: 'image'}}/>
                </div>
              })()}
          {bill.source_text && <div className="mt-3">
            <p className="text-xs text-muted-foreground mb-1">原消息</p>
            <p className="text-sm whitespace-pre-wrap break-words rounded-lg
              bg-black/[0.03] dark:bg-white/[0.04] px-3 py-2.5">
              {bill.source_text}</p>
          </div>}
          {(bill.supplements || []).map((supp: string, index: number) =>
            <p key={index} className="text-xs text-[#d97c06] mt-1.5">
              补充：{supp}</p>)}
          <div className="flex items-center gap-2 mt-4 text-sm">
            <span>地区</span>
            {(['hk', 'mo'] as const).map(region =>
              <Button key={region} size="sm"
                variant={draftRegion === region ? 'default' : 'outline'}
                onClick={() => setDraftRegion(region)}>
                {REGION_LABEL[region]}</Button>)}
          </div>
          <div className="mt-3 space-y-2">
            <div className="flex items-center gap-2 text-xs text-muted-foreground px-1">
              <span className="flex-1">产品</span>
              <span className="w-28 text-right">报价</span><span className="w-8"/></div>
            {draft.map((line, index) =>
              <div key={index} className="flex items-center gap-2">
                <Input className="flex-1 h-9" list="bk-fix-products"
                  value={line.name}
                  placeholder={line.unresolved ? '待补项目，选产品或改写名称' : '产品名'}
                  onChange={e => setDraft(draft.map((d, i) =>
                    i === index ? {...d, name: e.target.value} : d))}/>
                <Input className="w-28 h-9 text-right" type="number"
                  value={line.amount} placeholder="价格"
                  onChange={e => setDraft(draft.map((d, i) =>
                    i === index ? {...d, amount: e.target.value} : d))}/>
                <button type="button" aria-label="删除该条"
                  className="w-8 text-[#fa5151] text-lg leading-none"
                  onClick={() => setDraft(draft.filter((_, i) => i !== index))}>
                  ×</button>
              </div>)}
            <datalist id="bk-fix-products">
              {products.map((p: any) => <option key={p.id} value={p.name}/>)}
            </datalist>
            <div className="flex items-center">
              <button type="button" className="text-sm text-primary"
                onClick={() => setDraft([...draft, {name: '', amount: ''}])}>
                ＋ 添加产品</button>
              <span className="ml-auto text-sm">总数
                <b className="ml-2 text-base">{money(draftTotal, symbol)}</b></span>
            </div>
          </div>
          {showSupp && <div className="mt-3 space-y-2">
            <textarea rows={3} value={suppText}
              onChange={e => setSuppText(e.target.value)}
              placeholder="如：图片里马的价格是30，不是80；这是澳门的"
              className="w-full rounded-lg border border-black/[0.08] dark:border-white/[0.1] bg-transparent p-2 text-sm"/>
            <Button size="sm" disabled={busy === 'fix-' + bill.id || !suppText.trim()}
              onClick={() => void act('bookkeeping_supplement',
                {id: bill.id, text: suppText.trim()}, '已按补充重新出账')}>
              {busy === 'fix-' + bill.id ? '重新出账中…' : '发给 AI 重新出账'}</Button>
          </div>}
          <div className="sticky bottom-0 mt-4 -mx-1 px-1 py-2.5
              bg-background/95 backdrop-blur flex flex-wrap gap-2
              border-t border-black/[0.06] dark:border-white/[0.08]">
            <Button disabled={busy === 'fix-' + bill.id} onClick={() => void save()}>
              保存纠正并下一笔</Button>
            <Button variant="outline" disabled={busy === 'fix-' + bill.id}
              onClick={() => void act('bookkeeping_confirm_bill',
                {id: bill.id}, '已确认无误')}>
              ✓ 确认无误</Button>
            <Button variant="ghost" onClick={() => setShowSupp(!showSupp)}>
              补充说明重识别</Button>
            {bill.dup_suppressed &&
              <Button variant="ghost" disabled={busy === 'fix-' + bill.id}
                onClick={() => void act('bookkeeping_restore_duplicate',
                  {id: bill.id}, '已恢复成 2 笔')}>
                恢复成 2 笔</Button>}
            <span className="ml-auto flex gap-1">
              <Button variant="ghost" onClick={() => advance(bill.id, false)}>跳过</Button>
              <Button variant="ghost" className="text-[#fa5151]"
                disabled={busy === 'fix-' + bill.id}
                onClick={() => window.confirm('作废这张账？作废后不计入总账单。')
                  && void act('bookkeeping_void_bill', {id: bill.id}, '已作废')}>
                作废</Button>
            </span>
          </div>
        </section>}
      </div>}
  </div>
}

/** API历史: every model call (request/response/duration/usage).
 *  API keys are never recorded. */
export function ApiHistoryPage() {
  const [entries, setEntries] = useState<any[]>([])
  const [purposes, setPurposes] = useState<Record<string, string>>({})
  const [purpose, setPurpose] = useState('')
  const [query, setQuery] = useState('')
  const [openId, setOpenId] = useState('')
  const load = useCallback(async () => {
    try {
      const result = await call('bookkeeping_api_history',
        {purpose, query, limit: 200})
      setEntries(result.entries || [])
      setPurposes(result.purposes || {})
    } catch (e) { report(e) }
  }, [purpose, query])
  useEffect(() => { void load() }, [load])
  return <div className="p-4 space-y-3">
    <header className="page-heading"><h2>API历史</h2>
      <p className="text-sm text-muted-foreground">
        每次大模型调用的请求和响应都在这里（最近500条，凌晨清理时一并清掉；
        不记录 API Key，图片只记大小）。</p></header>
    <div className="flex flex-wrap items-center gap-2">
      <select className="h-8 rounded-md border bg-transparent px-2 text-sm"
        value={purpose} onChange={e => setPurpose(e.target.value)}>
        <option value="">全部用途</option>
        {Object.entries(purposes).map(([key, label]) =>
          <option key={key} value={key}>{label}</option>)}
      </select>
      <span className="relative">
        <Search className="w-4 h-4 absolute left-2 top-2 text-muted-foreground"/>
        <Input className="pl-8 h-8 w-64" placeholder="搜索模型/请求/响应"
          value={query} onChange={e => setQuery(e.target.value)}/>
      </span>
      <Button size="sm" variant="outline" onClick={() => void load()}>刷新</Button>
      <span className="text-sm text-muted-foreground">共 {entries.length} 条</span>
    </div>
    <div className="space-y-2">
      {entries.map(entry => <section key={entry.id}
        className="rounded-xl border border-black/[0.06] dark:border-white/[0.08] p-3">
        <button type="button" className="w-full text-left"
          onClick={() => setOpenId(openId === entry.id ? '' : entry.id)}>
          <span className="flex flex-wrap items-center gap-2 text-sm">
            <b>{entry.purpose_label}</b>
            <span className={entry.ok ? 'text-[#07a854]' : 'text-[#fa5151]'}>
              {entry.ok ? '成功' : '失败'}</span>
            <span className="text-muted-foreground">
              {dateTime(entry.at)} · {entry.model_label
                ? `${entry.model_label}（${entry.model}）` : entry.model} ·
              {(entry.duration_ms / 1000).toFixed(1)}秒
              {entry.usage?.total_tokens
                ? ` · ${entry.usage.total_tokens} tokens` : ''}</span>
          </span>
          <span className="block text-xs text-muted-foreground truncate mt-1">
            {entry.error || entry.request_summary}</span>
        </button>
        {openId === entry.id && <div className="mt-3 space-y-3 text-xs">
          <div><b>接口</b> {entry.endpoint}
            {entry.usage?.prompt_tokens !== undefined &&
              <> · 输入 {entry.usage.prompt_tokens} / 输出
                {entry.usage.completion_tokens} tokens</>}</div>
          <div><b>请求</b>
            <pre className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-black/[0.04] dark:bg-white/[0.06] p-2">{entry.request}</pre></div>
          <div><b>响应</b>
            <pre className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-black/[0.04] dark:bg-white/[0.06] p-2">{entry.error || entry.response}</pre></div>
        </div>}
      </section>)}
      {!entries.length && <p className="text-sm text-muted-foreground">
        还没有调用记录，识别一次账单后这里就会有。</p>}
    </div>
  </div>
}
