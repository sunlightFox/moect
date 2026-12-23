"use client"

import { useState, useEffect, useRef, useId } from "react"
import {ArchiveOptions,useArchivePreferences} from "@/src/ArchiveOptions"
import { Dialog, DialogContent, DialogTitle, type DialogTriggerShape } from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import type { PreviewFilter } from "./message-preview-modal"
import { DateRangePicker } from "@/components/ui/date-range-picker"
import { Users, User, FolderOpen, HelpCircle } from "lucide-react"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Tooltip, TooltipTrigger, TooltipContent } from "@/components/ui/tooltip"
import { ScrollArea } from "@/components/ui/scroll-area"
import { toggleSkipResourceType, type SkipDownloadResourceType } from "@/lib/skip-resource-types"
import { EXPORT_OPTION_TOOLTIPS } from "@/lib/export-option-tooltips"
import { toast } from "@/components/ui/toast"

const PILL_INPUT =
  "h-[36px] px-3.5 rounded-full border-0 bg-black/[0.04] dark:bg-white/[0.06] text-[13px] outline-none placeholder:text-muted-foreground/70 focus:bg-black/[0.06] dark:focus:bg-white/[0.09] transition-colors"
const PILL_TEXTAREA =
  "px-3.5 py-2.5 rounded-[18px] border-0 bg-black/[0.04] dark:bg-white/[0.06] text-[13px] outline-none placeholder:text-muted-foreground/70 focus:bg-black/[0.06] dark:focus:bg-white/[0.09] transition-colors"
const SECTION_TITLE = "text-[14px] font-medium text-foreground mb-5"
const EXPORT_FORMATS = ['HTML', 'JSON', 'TXT', 'CSV', 'JSONL', 'MD', 'XLSX', 'SQLite'] as const
type ExportFormat = typeof EXPORT_FORMATS[number]

export interface BatchExportItem {
  type: 'group' | 'friend'
  id: string
  name: string
  avatarUrl?: string
}

interface BatchExportDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  items: BatchExportItem[]
  outputDir: string
  onChooseOutput: () => Promise<void>
  initialFilter?: PreviewFilter
  triggerShape?: DialogTriggerShape
  onExport: (config: BatchExportConfig) => Promise<void>
}

export interface BatchExportConfig {
  format: ExportFormat
  timeRange: 'all' | 'recent' | 'custom'
  customStartDate?: string
  customEndDate?: string
  includeSystemMessages: boolean
  quickExport: boolean
  includeAvatars: boolean
  allowRemoteMedia: boolean
  skipDownloadResourceTypes?: SkipDownloadResourceType[]
  keywords: string
  archiveZip: boolean
  archiveEncrypt: boolean
  archivePassword?: string
}

function ExportSwitch({id,title,description,checked,disabled,onChange}:{id:string,title:string,description:string,checked:boolean,disabled?:boolean,onChange:(value:boolean)=>void}) {
  return <div className="flex items-center justify-between gap-6 px-5 py-4"><div className="min-w-0"><label htmlFor={id} className="block text-[13px] font-medium cursor-pointer">{title}</label><p id={id+'-description'} className="text-[12px] text-muted-foreground leading-relaxed mt-1">{description}</p></div><Switch id={id} aria-describedby={id+'-description'} checked={checked} disabled={disabled} onCheckedChange={onChange}/></div>
}

export function BatchExportDialog({ open, onOpenChange, items, outputDir, onChooseOutput, initialFilter, triggerShape, onExport }: BatchExportDialogProps) {
  const didInitRef = useRef(false)
  const pathHeadingId = useId()
  const keywordsHeadingId = useId()
  const [format, setFormat] = useState<ExportFormat>('HTML')
  const [timeRange, setTimeRange] = useState<'all' | 'recent' | 'custom'>('all')
  const [customStartDate, setCustomStartDate] = useState('')
  const [customEndDate, setCustomEndDate] = useState('')
  const [submitError, setSubmitError] = useState<string | null>(null)
  const invalidDateRange = timeRange === "custom" && (!customStartDate && !customEndDate ||
    !!customStartDate && !!customEndDate && customEndDate < customStartDate)
  const [isExporting, setIsExporting] = useState(false)
  const [choosingOutput, setChoosingOutput] = useState(false)
  
  const [itemsPage,setItemsPage]=useState(0)
  const itemPages=Math.max(1,Math.ceil(items.length/100)),itemPage=Math.min(itemsPage,itemPages-1)
  const itemRows=items.slice(itemPage*100,itemPage*100+100)
  useEffect(()=>{setItemsPage(0)},[open,items.length])
  const [includeSystemMessages, setIncludeSystemMessages] = useState(true)
  const [quickExport, setQuickExport] = useState(false)
  const [includeAvatars, setIncludeAvatars] = useState(true)
  const [allowRemoteMedia, setAllowRemoteMedia] = useState(false)
  const [skipDownloadResourceTypes, setSkipDownloadResourceTypes] = useState<SkipDownloadResourceType[] | undefined>(undefined)
  const [keywords, setKeywords] = useState('')
  const packaging=useArchivePreferences(open)
  const {zip:archiveZip,encrypt:archiveEncrypt,password:archivePassword}=packaging
  // 对话框打开时重置所有状态
  useEffect(() => {
    if (didInitRef.current) return
    if (open) {
      setFormat('HTML')
      setTimeRange(initialFilter?.start || initialFilter?.end ? 'custom' : 'all')
      setCustomStartDate(initialFilter?.start || '')
      setCustomEndDate(initialFilter?.end || '')
      setSubmitError(null)
      setIsExporting(false)
      setIncludeSystemMessages(true)
      setQuickExport(false)
      setIncludeAvatars(true)
      setAllowRemoteMedia(false)
      setSkipDownloadResourceTypes(undefined)
      setKeywords(initialFilter?.query || '')
      didInitRef.current = true
    }
  }, [open, initialFilter])

  useEffect(() => {
    if (!open) {
      didInitRef.current = false
    }
  }, [open])



  const handleExport = async () => {
    if (isExporting || choosingOutput || invalidDateRange) return
    setSubmitError(null)
    setIsExporting(true)

    const config: BatchExportConfig = {
      format, timeRange,
      customStartDate: timeRange === 'custom' ? customStartDate : undefined,
      customEndDate: timeRange === 'custom' ? customEndDate : undefined,
      includeSystemMessages, quickExport, includeAvatars: format !== 'SQLite' && includeAvatars, allowRemoteMedia: allowRemoteMedia && !quickExport,
      skipDownloadResourceTypes: skipDownloadResourceTypes || [],
      keywords, archiveZip, archiveEncrypt, archivePassword:archivePassword||undefined,
    }

    try {
      await packaging.flush()
      await onExport(config)
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : '创建任务失败')
    } finally {
      setIsExporting(false)
    }
  }

  const handleClose = async () => {
    if (!isExporting && !choosingOutput) {
      try {
        await packaging.savePassword()
      } catch (error) {
        toast.error('设置保存失败', {description:error instanceof Error ? error.message : '请检查数据目录的写入权限'})
      } finally {
        onOpenChange(false)
      }
    }
  }

  const chooseOutput = async () => {
    setChoosingOutput(true)
    try {
      await onChooseOutput()
    } finally {
      setChoosingOutput(false)
    }
  }


  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent workspace frosted triggerShape={triggerShape}>
        <DialogTitle className="sr-only">批量导出聊天记录</DialogTitle>

        <div className="flex-1 flex min-h-0 w-full">
          {/* 左侧 - 选中的会话列表 */}
          <div className="w-2/5 max-w-[500px] min-w-[300px] flex-shrink-0 flex flex-col pt-12 pl-12 pr-8 pb-6">
            <h1 className="text-[20px] font-semibold text-foreground mb-2">批量导出聊天记录</h1>
            <p className="text-[13px] text-muted-foreground mb-8 leading-relaxed">已选择 {items.length} 个会话进行批量导出。</p>
            
            <div className="flex-1 overflow-hidden">
              <ScrollArea className="h-full rounded-2xl p-2 bg-black/[0.02] dark:bg-white/[0.03]">
                <div className="space-y-1">
                  {itemRows.map(item => (
                    <div key={`${item.type}_${item.id}`} className="flex items-center gap-3 p-3 rounded-xl hover:bg-muted/50">
                      <Avatar className="w-9 h-9">
                        {item.avatarUrl && <AvatarImage src={item.avatarUrl} alt={item.name} />}
                        <AvatarFallback className="text-[13px]">
                          {item.name ? item.name.slice(0, 1) : item.type === 'group' ? <Users className="w-4 h-4" /> : <User className="w-4 h-4" />}
                        </AvatarFallback>
                      </Avatar>
                      <p className="flex-1 min-w-0 font-medium text-sm truncate text-foreground">{item.name}</p>
                    </div>
                  ))}
                </div>
              </ScrollArea>
            </div>
            {itemPages>1&&<div role="group" aria-label="所选会话分页" className="mt-3 flex items-center justify-between gap-2 text-xs text-muted-foreground"><Button size="sm" variant="ghost" disabled={itemPage===0} onClick={()=>setItemsPage(itemPage-1)}>上一页</Button><span>{itemPage+1} / {itemPages} 页</span><Button size="sm" variant="ghost" disabled={itemPage+1===itemPages} onClick={()=>setItemsPage(itemPage+1)}>下一页</Button></div>}
          </div>

          {/* 右侧 - 配置选项 */}
          <div className="mt-2 mr-2 flex-1 min-w-0 overflow-y-auto px-10 xl:px-12 pt-10 pb-8">
            <div className="w-full max-w-[760px] mx-auto space-y-10">
              {/* 导出格式 */}
              <section>
                <h2 className={SECTION_TITLE}>导出格式</h2>
                <div role="group" aria-label="导出格式" className="grid w-full max-w-xl gap-1 overflow-x-auto rounded-[20px] bg-black/[0.04] p-1 dark:bg-white/[0.06]" style={{gridTemplateColumns:`repeat(${EXPORT_FORMATS.length},minmax(max-content,1fr))`}}>
                  {EXPORT_FORMATS.map((fmt) => {
                    const active = format === fmt
                    return (
                      <button
                        key={fmt}
                        type="button"
                        disabled={isExporting}
                        aria-pressed={active}
                        className={[
                          "h-[30px] whitespace-nowrap rounded-full px-1 text-[13px] font-medium transition-colors",
                          active
                            ? "bg-white dark:bg-white/10 text-foreground shadow-[0_1px_2px_rgba(0,0,0,0.06)]"
                            : "text-muted-foreground hover:text-foreground"
                        ].join(" ")}
                        onClick={() => !isExporting && setFormat(fmt)}
                      >
                        {fmt}
                      </button>
                    )
                  })}
                </div>
                {format==='SQLite'&&<p className="mt-2 text-xs text-muted-foreground">在 Chatlog Web 导入 chatlog.db，再按文件夹关联媒体。</p>}
              </section>

              {/* 时间范围 */}
              <section>
                <h2 className={SECTION_TITLE + " flex items-center gap-1.5"}>
                  时间范围
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <HelpCircle className="w-[14px] h-[14px] text-muted-foreground/60 hover:text-muted-foreground transition-colors outline-none cursor-pointer" />
                    </TooltipTrigger>
                    <TooltipContent side="top" className="max-w-[250px]">
                      {EXPORT_OPTION_TOOLTIPS.allMessages}
                    </TooltipContent>
                  </Tooltip>
                </h2>
                <div className="space-y-2">
                  <div className="inline-flex items-center flex-wrap gap-1 p-1 rounded-[20px] bg-black/[0.04] dark:bg-white/[0.06] w-fit max-w-full">
                    {([
                      { value: 'all', label: '全部消息' },
                      { value: 'recent', label: '最近 3 个月' },
                    ] as const).map((option) => {
                      const active = timeRange === option.value
                      return (
                        <button
                          key={option.value}
                          type="button"
                          disabled={isExporting}
                          aria-pressed={active}
                          className={[
                            "px-5 h-[30px] text-[13px] font-medium rounded-full transition-all",
                            active
                              ? "bg-white dark:bg-white/10 text-foreground shadow-[0_1px_2px_rgba(0,0,0,0.06)]"
                              : "text-muted-foreground hover:text-foreground"
                          ].join(" ")}
                          onClick={() => setTimeRange(option.value)}
                        >
                          {option.label}
                        </button>
                      )
                    })}
                    <DateRangePicker
                      className="export-date-segment"
                      triggerLabel="自定义"
                      pressed={timeRange === 'custom'}
                      disabled={isExporting}
                      startTime={customStartDate}
                      endTime={customEndDate}
                      onChange={(start, end) => {
                        setCustomStartDate(start)
                        setCustomEndDate(end)
                        setTimeRange(current => start && end ? 'custom' : current === 'custom' ? 'all' : current)
                      }}
                    />
                  </div>
                  {timeRange === 'custom' && <p className="text-xs text-muted-foreground tabular-nums">{customStartDate.replace('T',' ') || '不限开始时间'} 至 {customEndDate.replace('T',' ') || '不限结束时间'}</p>}
                  {invalidDateRange && <p role="alert" className="text-[13px] text-red-600 dark:text-red-400">请选择有效的时间范围</p>}
                </div>
              </section>

              <section>
                <h2 className={SECTION_TITLE}>导出内容</h2>
                <div className="rounded-2xl border border-black/[0.06] dark:border-white/[0.08] divide-y divide-black/[0.05] dark:divide-white/[0.06]">
                  <ExportSwitch id="include-system-messages" title="包含系统消息" description="保留群通知、撤回提示等系统消息；关闭后也会过滤合并转发中的系统消息。" checked={includeSystemMessages} onChange={setIncludeSystemMessages} disabled={isExporting}/>
                  <ExportSwitch id="quick-export" title="快速导出（跳过全部资源）" description="保留消息与卡片信息，不复制或下载附件、缩略图和头像，不进行媒体解密与转码。" checked={quickExport} onChange={setQuickExport} disabled={isExporting}/>
                  {([
                    {type:'file', title:'仅保留文件元数据，不导出文件', description:'保留已有文件名、大小等信息，不复制或下载文档和其他文件；其他媒体按各自开关处理。'},
                    {type:'image', title:'不导出图片和动画表情', description:'跳过图片、GIF 表情和卡片缩略图的复制、下载及解密。'+(format==='SQLite'?'':'头像由下方开关单独控制。')},
                    {type:'video', title:'不导出视频', description:'不复制、下载或转码视频，减少磁盘占用；保留视频消息及已有信息。'},
                    {type:'audio', title:'不导出语音', description:'不提取或下载语音文件，保留对应的语音消息记录。'},
                  ] as const).map(option=><ExportSwitch key={option.type} id={'skip-'+option.type} title={option.title} description={option.description} checked={quickExport || !!skipDownloadResourceTypes?.includes(option.type)} disabled={isExporting || quickExport} onChange={enabled=>setSkipDownloadResourceTypes(current=>toggleSkipResourceType(current,option.type,enabled))}/>)}
                  {format!=='SQLite'&&<ExportSwitch id="include-avatars" title="导出头像" description="将可用头像一起保存到归档中；关闭后使用姓名首字作为占位。" checked={includeAvatars && !quickExport} onChange={setIncludeAvatars} disabled={isExporting || quickExport}/>}
                  <ExportSwitch id="allow-remote-media" title="联网补下载附件" description={format==='SQLite'?'默认读取本机已有资源。开启后，可尝试下载仍有有效链接的附件。':'默认读取本机已有资源。开启后，可尝试下载仍有有效链接的附件和头像。'} checked={allowRemoteMedia && !quickExport} onChange={setAllowRemoteMedia} disabled={isExporting || quickExport}/>
                </div>
              </section>

              <div className="space-y-6">
                <section>
                  <h2 id={pathHeadingId} className={SECTION_TITLE}>导出路径</h2>
                  <div className="flex gap-2">
                    <Input aria-labelledby={pathHeadingId} placeholder="使用设置中的导出目录，可点击右侧文件夹更改" value={outputDir} readOnly disabled={isExporting} className={PILL_INPUT + " flex-1"} />
                    <Button variant="outline" size="icon" disabled={isExporting || choosingOutput} className="rounded-full shrink-0" title="选择文件夹" onClick={chooseOutput}><FolderOpen className="w-4 h-4" /></Button>
                  </div>
                </section>

                <section>
                  <h2 id={keywordsHeadingId} className={SECTION_TITLE}>关键词过滤</h2>
                  <Textarea aria-labelledby={keywordsHeadingId} placeholder="输入关键词或发送者，留空导出全部" value={keywords} onChange={(e) => setKeywords(e.target.value)} disabled={isExporting} rows={2} className={PILL_TEXTAREA + " w-full"} />
                </section>
                <ArchiveOptions model={packaging} disabled={isExporting}/>
              </div>

            </div>
          </div>
        </div>

        {submitError && <p role="alert" className="px-10 py-2 text-sm text-red-600">{submitError}</p>}
        {/* 底部操作栏 */}
        <div className="h-[72px] flex items-center justify-between px-10 flex-shrink-0">
          <div className="text-[13px] font-medium text-muted-foreground">
            <span className="text-foreground">{isExporting ? '正在创建导出任务…' : `配置就绪，将导出 ${items.length} 个会话`}</span>
          </div>
          <div className="flex items-center gap-3">
            <Button variant="outline" onClick={handleClose} disabled={isExporting || choosingOutput} className="rounded-full text-[13px] h-8">
              取消
            </Button>
            <Button onClick={handleExport} disabled={!packaging.loaded || !items.length || isExporting || choosingOutput || invalidDateRange} className="rounded-full text-[13px] h-8 px-6 bg-primary text-primary-foreground hover:bg-primary/90">
              {isExporting ? '正在创建任务…' : '开始批量导出'}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
