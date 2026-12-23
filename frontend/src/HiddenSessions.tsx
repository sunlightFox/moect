import {useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent} from 'react'
import {Search} from 'lucide-react'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import {Button} from '@/components/ui/button'
import {Dialog, DialogContent, DialogDescription, DialogTitle, useDialogTriggerShape} from '@/components/ui/dialog'
import {Loader} from '@/components/ui/loader'
import {PagePicker} from '@/components/ui/page-picker'
import {toast} from '@/components/ui/toast'
import {call} from './native'

type HiddenRow = {username:string; display:string; missing:boolean}
type Visibility = {session_scope:string; hide_help_seen:boolean; hidden_session_count:number; last_export_available:boolean}
type Trigger = MouseEvent<HTMLButtonElement>
const pageSize = 40

export function useHiddenSessions(state:Visibility|null, disabled:boolean,
  onSaved:(next:Visibility, hidden?:string[])=>void) {
  const [shape,recordShape] = useDialogTriggerShape()
  const [panel,setPanel] = useState<{scope:string; hide?:string[]}|null>(null)
  const [saving,setSaving] = useState(false)
  const scope = state?.session_scope || ''
  const busy = disabled || saving
  useEffect(()=>setPanel(null),[scope])

  function close() {
    if (!saving) setPanel(null)
  }
  async function save(ids:string[], hidden:boolean) {
    if (busy || !scope || !ids.length) return
    setSaving(true)
    try {
      const next = await call('set_sessions_hidden',{scope, sessions:ids, hidden})
      setPanel(null)
      onSaved(next, hidden ? ids : undefined)
    } catch (error) {
      toast.error(hidden ? '未能隐藏会话' : '未能恢复会话',{description:(error as Error).message})
    } finally {
      setSaving(false)
    }
  }
  function hide(event:Trigger, ids:string[]) {
    if (state?.hide_help_seen) return void save(ids,true)
    recordShape(event)
    setPanel({scope, hide:ids})
  }
  function showList(event:Trigger) {
    toast.dismiss('session-visibility')
    recordShape(event)
    setPanel({scope})
  }
  const active = !!panel && panel.scope === scope
  const dialog = <>
    <Dialog open={active && !!panel.hide} onOpenChange={close}>
      <DialogContent frosted triggerShape={shape} className="max-w-md w-[calc(100%_-_2rem)] max-h-[calc(100vh_-_2rem)]" scrollAreaClassName="p-6 space-y-4">
        <DialogTitle>隐藏会话</DialogTitle>
        <DialogDescription className="text-[14px] leading-relaxed text-foreground/80">
          选中的会话将从 Moect 的会话列表中隐藏，重启软件或更新快照后也不会显示。聊天记录和已导出的文件都会保留。
        </DialogDescription>
        <p className="text-[14px] leading-relaxed text-foreground/80">
          需要恢复时，打开「设置 → 数据来源 → 隐藏列表」，勾选会话后点击「恢复所选」。
        </p>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={close} disabled={saving}>取消</Button>
          <Button disabled={busy} onClick={()=>panel?.hide && save(panel.hide,true)}>确认隐藏</Button>
        </div>
      </DialogContent>
    </Dialog>
    <Dialog open={active && !panel.hide} onOpenChange={close}>
      <DialogContent frosted triggerShape={shape} className="flex flex-col gap-3 p-6 max-w-md w-[calc(100%_-_2rem)] max-h-[calc(100vh_-_2rem)]">
        <DialogTitle>隐藏列表</DialogTitle>
        <HiddenList scope={scope} expected={state?.hidden_session_count || 0} busy={busy} close={close} restore={ids=>save(ids,false)}/>
      </DialogContent>
    </Dialog>
  </>
  return {dialog, saving, hide:scope && !busy ? hide : undefined, showList:scope && !busy ? showList : undefined}
}

function HiddenList({scope,expected,busy,close,restore}:{
  scope:string; expected:number; busy:boolean; close:()=>void; restore:(ids:string[])=>void
}) {
  const [rows,setRows] = useState<HiddenRow[]>([])
  const [loading,setLoading] = useState(true)
  const [error,setError] = useState('')
  const [search,setSearch] = useState('')
  const [page,setPage] = useState(1)
  const [chosen,setChosen] = useState(new Set<string>())
  const list = useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{list.current?.scrollTo(0,0)},[page,search])
  useEffect(()=>{
    let current = true
    call('hidden_sessions',{scope})
      .then(data=>{if (current) setRows(data)})
      .catch(e=>{if (current) setError(e.message)})
      .finally(()=>{if (current) setLoading(false)})
    return ()=>{current=false}
  },[scope])

  const matches = useMemo(()=>{
    const term = search.trim().toLowerCase()
    return term ? rows.filter(r=>r.display.toLowerCase().includes(term) || r.username.toLowerCase().includes(term)) : rows
  },[rows,search])
  const total = loading ? expected : rows.length
  const pages = Math.ceil(matches.length/pageSize)
  const count = matches.reduce((n,r)=>n+Number(chosen.has(r.username)),0)
  function select(items:HiddenRow[], checked:boolean) {
    const next = new Set(chosen)
    for (const row of items) checked ? next.add(row.username) : next.delete(row.username)
    setChosen(next)
  }

  return <>
    <DialogDescription className="sr-only">勾选需要在会话列表中重新显示的会话</DialogDescription>
    {total ? <>
      <label className="flex shrink-0 items-center gap-2 rounded-full bg-muted/60 px-3 h-9 focus-within:ring-2 focus-within:ring-primary/40">
        <Search className="size-4 text-muted-foreground"/>
        <input type="search" autoComplete="off" aria-label="搜索会话名称或 ID" placeholder="搜索会话名称或 ID"
          className="min-w-0 flex-1 bg-transparent text-sm outline-none" value={search}
          onChange={event=>{setSearch(event.target.value);setPage(1)}}/>
      </label>
      <div className="flex shrink-0 items-center gap-3 px-2.5 text-[13px]">
        <SelectionCheckbox label="全选" showLabel title="选择全部搜索结果，包含其他页"
          disabled={busy || !matches.length} checked={count===0 ? false : count===matches.length || 'mixed'}
          onCheckedChange={checked=>select(matches,checked)}/>
        <span className="flex-1 text-muted-foreground tabular-nums">已选 {chosen.size} 项</span>
        {pages>1 && <PagePicker page={page} total={pages} disabled={busy} onChange={setPage}/>}
      </div>
      <div ref={list} className="min-h-0 -mt-2 overflow-y-auto overscroll-contain space-y-1" style={{height:Math.min(6,total)*56}}>
        {matches.slice((page-1)*pageSize,page*pageSize).map(row=>
          <SelectionCheckbox key={row.username} label={row.display+' '+row.username} title={row.display+' · '+row.username}
            checked={chosen.has(row.username)} disabled={busy} onCheckedChange={checked=>select([row],checked)}>
            <span className="min-w-0">
              <span className="block truncate text-sm font-medium">{row.display}</span>
              {(row.missing || row.display!==row.username) &&
                <span className="block truncate text-xs text-muted-foreground">{row.missing ? '当前快照中未找到此会话' : row.username}</span>}
            </span>
          </SelectionCheckbox>)}
        {loading ? <Loader size={18} className="mx-auto mt-4"/> : !matches.length && <p className="pt-4 text-center text-sm text-muted-foreground">没有匹配的会话</p>}
      </div>
    </> : <div role="status" className="flex justify-center py-6 text-sm text-muted-foreground">
      {loading ? <Loader size={18}/> : error || '暂无隐藏的会话'}
    </div>}
    <div className="flex shrink-0 justify-end gap-2">
      <Button variant="ghost" onClick={close}>{total ? '取消' : '关闭'}</Button>
      {!!total && <Button disabled={busy || !chosen.size} onClick={()=>restore([...chosen])}>恢复所选</Button>}
    </div>
  </>
}
