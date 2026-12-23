import {useRef,useState,type MouseEvent} from 'react'
import {Button} from '@/components/ui/button'
import {Dialog,DialogContent,DialogDescription,DialogTitle,useDialogTriggerShape} from '@/components/ui/dialog'
import {Loader} from '@/components/ui/loader'
import {toast} from '@/components/ui/toast'
import {call} from './native'

const labels={before:'补更早的',after:'补最新的',both:'两边都补'}
type Choice={direction:keyof typeof labels;added:number;changed:number;legacy:boolean;remote:boolean}
type Preview={token:string;name:string;updated_at:string;count:number;batch:number;choices:Choice[];selected?:Choice}
export type OpenIncremental=(event:MouseEvent<HTMLElement>,id?:string)=>void

export function useIncrementalExport(connected:boolean,onQueued:()=>void){
  const [open,setOpen]=useState(false),[submitting,setSubmitting]=useState(false)
  const [result,setResult]=useState<Preview|string|null>(null)
  const preview=typeof result==='string'?null:result, choice=preview?.selected
  const [shape,recordShape]=useDialogTriggerShape()
  const pending=useRef<Promise<any>|null>(null),sequence=useRef(0)

  function close(){
    if(submitting)return
    if(pending.current||preview)void call('cancel_incremental_preview',{request:sequence.current}).catch(()=>{})
    pending.current=null
    setOpen(false)
  }
  async function inspect(event?:MouseEvent<HTMLElement>,id?:string){
    if(pending.current)return
    if(!connected){toast.info('请先连接原账号或打开聊天备份');return}
    if(event)recordShape(event)
    setResult(null);setOpen(true)
    const request=call(id?'preview_incremental':'choose_incremental',{id,request:++sequence.current})
    pending.current=request
    try{
      const data=await request
      // A dismissed preview must not replace a newer archive selection.
      if(pending.current!==request)return
      if(data.cancelled)setOpen(false)
      else setResult({...data,selected:data.choices.find((c:Choice)=>c.direction==='after')??data.choices[0]})
    }catch(e){
      if(pending.current===request)setResult((e as Error).message||'无法核对归档，请重新选择。')
    }finally{
      if(pending.current===request)pending.current=null
    }
  }
  async function start(){
    if(!open||pending.current||!choice)return
    setSubmitting(true)
    try{
      pending.current=call('start_incremental',{token:preview.token,direction:choice.direction})
      await pending.current
      setOpen(false);onQueued()
    }catch(e){
      setResult((e as Error).message||'无法开始更新，请重新选择归档。')
    }finally{
      pending.current=null;setSubmitting(false)
    }
  }
  const canChoose=preview&&preview.choices.length>1
  const dialog=<Dialog open={open} onOpenChange={next=>{if(!next)close()}}>
    <DialogContent frosted triggerShape={shape} className="max-w-md w-[calc(100%_-_2rem)] max-h-[calc(100vh_-_2rem)]" scrollAreaClassName="p-6 space-y-4">
      <div>
        <DialogTitle>增量更新</DialogTitle>
        <DialogDescription className="mt-2 leading-relaxed text-foreground/80">从当前快照补充更早或最新的消息。如果缺少近期消息，请先刷新快照。</DialogDescription>
      </div>
      {typeof result==='string'?<p role="alert" className="break-words text-sm leading-relaxed text-red-700 dark:text-red-300">{result}</p>:preview?
        <div className="rounded-xl bg-muted/50 px-4 py-3 space-y-2">
          <p className="truncate text-sm font-medium" title={preview.name}>{preview.name}</p>
          <p className="text-xs text-foreground/80">上次更新 {preview.updated_at.replace('T',' ')}</p>
          <div role="status" className="flex flex-wrap gap-x-5 gap-y-1 text-sm tabular-nums">
            <span>已有 {preview.count.toLocaleString()} 条</span>
            {!!preview.batch&&choice&&<span>{preview.batch.toLocaleString()} 个会话中有 {choice.changed.toLocaleString()} 个可更新</span>}
            {!canChoose&&<span className="font-medium text-foreground">
              {choice?(choice.direction==='before'?'补更早的 ':'新增 ')+choice.added.toLocaleString()+' 条':'暂无新增消息'}
            </span>}
          </div>
          {canChoose&&<div role="group" aria-label="补充范围" className="grid grid-cols-3 gap-1 rounded-2xl bg-black/[0.04] p-1 dark:bg-white/[0.06]">
            {preview.choices.map(option=>
              <button key={option.direction} type="button" aria-pressed={option===choice} disabled={submitting}
                className="rounded-xl px-1 py-2 text-[13px] text-foreground/80 transition-colors hover:text-foreground aria-pressed:bg-background aria-pressed:text-foreground aria-pressed:shadow-sm dark:aria-pressed:bg-white/15"
                onClick={()=>setResult({...preview,selected:option})}>
                <span className="block font-medium">{labels[option.direction]}</span>
                <span className="block text-xs tabular-nums">{option.added.toLocaleString()} 条</span>
              </button>)}
          </div>}
          {choice?.legacy&&<p className="text-[13px] leading-relaxed text-amber-800 dark:text-amber-200">这是旧版归档，请确认账号和会话内容无误。更新时会一并升级归档。</p>}
          {choice?.remote&&<p className="text-xs text-foreground/80">沿用上次设置，允许联网补充新增消息的资源。</p>}
        </div>:
        <div role="status" className="flex items-center justify-center gap-2 py-6 text-sm text-foreground/80"><Loader size={16}/>正在核对归档…</div>}
      <div className="flex justify-end gap-2">
        {preview&&!choice?<Button onClick={close}>知道了</Button>:<>
          <Button variant="ghost" disabled={submitting} onClick={close}>取消</Button>
          {typeof result==='string'?<Button onClick={()=>inspect()}>重新选择归档</Button>:
            <Button disabled={!choice||submitting} onClick={start}>{submitting?'正在提交…':'开始更新'}</Button>}
        </>}
      </div>
    </DialogContent>
  </Dialog>
  return {openIncremental:inspect,dialog}
}
