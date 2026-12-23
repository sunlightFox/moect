"use client"

import { useState, useEffect, useRef } from "react"
import {LocalMediaPreview} from "@/src/LocalMediaPreview"
import {WeChatText} from "@/src/WeChatText"
import { Button } from "@/components/ui/button"
import { PagePicker } from "./page-picker"
import { DateRangePicker } from "@/components/ui/date-range-picker"
import { Dialog, DialogContent, DialogTitle, type DialogTriggerShape } from "@/components/ui/dialog"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Loader } from "@/components/ui/loader"
import {
  Search,
  Users,
  User,
  RefreshCw,
  Download,
  X,
  ChevronLeft,
  ChevronRight,
} from "lucide-react"
import { cn } from "@/lib/utils"
import { call } from "@/src/native"
import { canLoadNextMessagePage } from "@/lib/message-preview-pagination"

export interface PreviewChat {
  type: 'group' | 'friend'
  id: string
  scope?: string
  name: string
}

interface MessagePreviewModalProps {
  open: boolean
  onClose: () => void
  chat: PreviewChat | null
  triggerShape?: DialogTriggerShape
  onExport?: (filter: PreviewFilter, event: React.MouseEvent<HTMLButtonElement>) => void
  onRefresh?: () => Promise<boolean | void>
  refreshing?: boolean
  revision?: string
}

interface Message {
  msgId: string
  msgTime: number
  senderUin: string
  senderAvatar?: string
  richContent?: any
  isSystem?: boolean
  elements: {textElement?: {content: string}}[]
  sendType: number
  sendMemberName?: string
  sendNickName?: string
}

interface MessagePreviewResponse {
  messages: Message[]
  totalCount: number
  totalPages: number
  hasNext: boolean
}

export type PreviewFilter = {start?: string; end?: string; query?: string}

function messageTime(timestamp: number) {
  // Match the archive's fixed UTC+08:00 clock, regardless of the viewer's timezone.
  if (!timestamp) return ''
  const date = new Date((timestamp + 8 * 3600) * 1000)
  return Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 19).replace('T', ' ') : ''
}

function messageText(text: string) {
  return text
    ? <span className="whitespace-pre-wrap [overflow-wrap:anywhere]"><WeChatText text={text}/></span>
    : <span className="text-muted-foreground/50 italic">无文本内容</span>
}

function ForwardPreview({record,depth=0}:{record:any,depth?:number}) {
  const [expanded,setExpanded]=useState(false)
  const [visible,setVisible]=useState(50)
  const rows=Array.isArray(record?.messages)?record.messages:[]
  return <details className="mt-2 min-w-0 max-w-full [overflow-wrap:anywhere] rounded-xl border border-black/[0.06] dark:border-white/[0.08] bg-black/[0.02] dark:bg-white/[0.03] p-3" onToggle={e=>setExpanded(e.currentTarget.open)}>
    <summary className="cursor-pointer text-sm font-medium text-foreground select-none">{record.title||'转发的聊天记录'}<span className="ml-2 text-xs font-normal text-muted-foreground">{record.total??rows.length} 条 · 点击展开</span></summary>
    {expanded&&<div className="mt-3 space-y-3 max-h-[55vh] overflow-auto">
      {rows.slice(0,visible).map((message:any,index:number)=>message.kind==='system'||[10000,10002].includes(Number(message.type))?<div key={index} title={message.time_str} className="px-4 py-2 text-center text-xs text-muted-foreground/70 whitespace-pre-wrap [overflow-wrap:anywhere]">{message.text}</div>:<div key={index} className="border-t border-black/[0.04] dark:border-white/[0.06] pt-2">
        <div className="text-xs text-muted-foreground"><span className="font-medium text-foreground/80">{message.sender||'转发消息'}</span><span className="ml-2">{message.time_str}</span></div>
        {message.forward&&depth<6?<ForwardPreview record={message.forward} depth={depth+1}/>:<div className="mt-1 text-sm whitespace-pre-wrap [overflow-wrap:anywhere] text-foreground/80"><WeChatText text={message.text}/></div>}
        {(message.quote||message.extra?.reply)&&<div className="mt-1 pl-2 border-l-2 border-primary/30 text-xs text-muted-foreground">{(message.quote||message.extra.reply).sender}：<WeChatText text={(message.quote||message.extra.reply).text}/></div>}
      </div>)}
      {visible<rows.length&&<Button size="sm" variant="ghost" onClick={()=>setVisible(n=>n+50)}>再显示 50 条</Button>}
      {record.notice&&<p className="text-xs text-muted-foreground">{record.notice}</p>}
    </div>}
  </details>
}

export function MessagePreviewModal({ open, onClose, chat, triggerShape, onExport, onRefresh, refreshing=false, revision }: MessagePreviewModalProps) {
  const fetchGeneration=useRef(0),previousRevision=useRef(revision)
  const [messages, setMessages] = useState<Message[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [currentPage, setCurrentPage] = useState(1)
  const [totalPages, setTotalPages] = useState(1)
  const [totalCount, setTotalCount] = useState(0)
  const [hasNext, setHasNext] = useState(false)
  const [searchQuery, setSearchQuery] = useState("")
  const [appliedFilter, setAppliedFilter] = useState<PreviewFilter>({})

  const fetchMessages = async (page: number, filter: PreviewFilter = appliedFilter) => {
    if (!chat) return
    const generation=++fetchGeneration.current
    setCurrentPage(page)
    setLoading(true)
    setError(null)

    try {
      const data: MessagePreviewResponse = await call('qce_preview', {
        scope: chat.scope,
        peer: {chatType: chat.type === 'group' ? 2 : 1, peerUid: chat.id}, page, limit: 50,
        filter: {
          startTime: filter.start ? Date.parse(filter.start + ':00+08:00') : 0,
          endTime: filter.end ? Date.parse(filter.end + ':59.999+08:00') : 0,
          query: filter.query ?? '',
        },
      })
      if(generation!==fetchGeneration.current)return
      const pages = Math.max(1, data.totalPages || 1)
      if (page > pages) return void fetchMessages(pages, filter)
      setMessages(data.messages || [])
      setTotalCount(data.totalCount || 0)
      setTotalPages(pages)
      setHasNext(data.hasNext || false)
    } catch (err) {
      if(generation!==fetchGeneration.current)return
      setError(err instanceof Error ? err.message : '获取消息失败')
    } finally {
      if(generation===fetchGeneration.current)setLoading(false)
    }
  }

  const refreshArchive=async()=>{
    const generation=fetchGeneration.current
    const pending=await onRefresh?.()
    if(!pending&&generation===fetchGeneration.current)void fetchMessages(currentPage)
  }
  useEffect(()=>{
    if(previousRevision.current===revision)return
    previousRevision.current=revision
    if(open&&chat)void fetchMessages(currentPage)
  },[revision])

  const applyFilter = (patch: PreviewFilter) => {
    const next = {...appliedFilter, ...patch}
    setAppliedFilter(next)
    void fetchMessages(1, next)
  }

  const handleSearch = () => applyFilter({query: searchQuery.trim()})

  const handleExport = (event: React.MouseEvent<HTMLButtonElement>) => {
    onExport?.(appliedFilter, event)
    onClose()
  }

  useEffect(() => {
    if (open && chat) {
      setMessages([])
      setTotalPages(1)
      setTotalCount(0)
      setSearchQuery("")
      setError(null)
      setHasNext(false)
      setAppliedFilter({})
      void fetchMessages(1, {})
    }
    return ()=>{fetchGeneration.current++}
  }, [open, chat])

  if (!chat) return null

  return (
    <Dialog open={open} onOpenChange={next => { if (!next) onClose() }}>
      <DialogContent workspace frosted triggerShape={triggerShape} className="moect-chat-preview" aria-describedby={undefined}>
        {/* Header */}
        <div className="px-6 py-4 flex items-center justify-between flex-shrink-0">
          <div className="flex items-center gap-3">
            <Avatar className="w-10 h-10 rounded-full">
              <AvatarFallback className="bg-muted text-muted-foreground rounded-full">
                {chat.type === 'group' ? <Users className="w-4 h-4" /> : <User className="w-4 h-4" />}
              </AvatarFallback>
            </Avatar>
            <div>
              <DialogTitle className="text-base leading-tight">{chat.name}</DialogTitle>
              <p className="text-xs text-muted-foreground">
                {chat.type === 'group' ? '群聊' : '好友'}
                <span aria-hidden className="mx-1 inline-block h-3 w-px translate-y-[2px] bg-current opacity-25" />
                {totalCount.toLocaleString()} 条消息
              </p>
            </div>
          </div>
          <button
            type="button"
            aria-label="关闭预览"
            onClick={onClose}
            className="w-8 h-8 flex items-center justify-center text-muted-foreground hover:text-foreground hover:bg-black/[0.04] dark:hover:bg-white/[0.06] rounded-full transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Filters - single compact row */}
        <div className="px-6 py-3 flex items-center gap-3 flex-shrink-0 flex-wrap">
          <DateRangePicker
            startTime={appliedFilter.start}
            endTime={appliedFilter.end}
            onChange={(start, end) => applyFilter({start, end})}
          />

          {/* Divider */}
          <div className="w-px h-5 bg-black/[0.06] dark:bg-white/[0.06]" />

          {/* Search */}
          <div className="flex items-center gap-2 flex-1 min-w-[200px]">
            <div className="flex-1 flex items-center gap-2 px-3 py-1.5 rounded-full">
              <Search className="w-3.5 h-3.5 text-muted-foreground/60" />
              <input
                type="text"
                placeholder="搜索消息内容..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleSearch()}
                className="flex-1 text-xs bg-transparent outline-none text-foreground placeholder:text-muted-foreground/60"
              />
              {(searchQuery || appliedFilter.query) && (
                <button aria-label="清除搜索" onClick={() => { setSearchQuery(""); applyFilter({query:""}) }}>
                  <X className="w-3.5 h-3.5 text-muted-foreground hover:text-foreground" />
                </button>
              )}
            </div>
            <Button size="sm" onClick={handleSearch} disabled={loading || (!searchQuery.trim() && !appliedFilter.query)} className="rounded-full h-7 text-xs px-3">
              搜索
            </Button>
          </div>
        </div>

        {/* Messages */}
        <div key={currentPage} className="flex-1 min-h-0 overflow-y-auto">
          <div className="px-2 py-4">
            {loading && (
              <div className="flex flex-col items-center justify-center py-20">
                <Loader size={20} className="text-muted-foreground/40 mb-3" />
                <p className="text-sm text-muted-foreground">加载中...</p>
              </div>
            )}

            {error && (
              <div className="flex flex-col items-center justify-center py-20">
                <p className="text-sm text-red-500 dark:text-red-400 mb-3">{error}</p>
                <Button variant="outline" size="sm" onClick={() => fetchMessages(currentPage)} className="rounded-full">重试</Button>
              </div>
            )}

            {!loading && !error && messages.length === 0 && (
              <div className="flex flex-col items-center justify-center py-20">
                <p className="text-sm text-muted-foreground">{appliedFilter.query || appliedFilter.start || appliedFilter.end ? '没有找到匹配的消息' : '暂无消息'}</p>
              </div>
            )}

            {!loading && !error && messages.length > 0 && (
              <div className="space-y-1">
                {messages.map((msg, idx) => {
                  const text = msg.elements.map(element => element.textElement?.content || '').join('')
                  if(msg.isSystem)return <div key={`${msg.msgId}-${idx}`} title={messageTime(msg.msgTime)} className="px-6 py-2 text-center text-xs text-muted-foreground/70 whitespace-pre-wrap [overflow-wrap:anywhere]">{messageText(text)}</div>
                  const isFromSelf = msg.sendType === 1
                  const title = typeof msg.richContent?.title === 'string' ? msg.richContent.title.trim() : ''
                  return (
                    <div
                      key={`${msg.msgId}-${idx}`}
                      className={cn(
                        "flex gap-3 px-4 py-3 rounded-xl transition-colors hover:bg-black/[0.02] dark:hover:bg-white/[0.02]",
                        isFromSelf && "bg-black/[0.02] dark:bg-white/[0.02]"
                      )}
                    >
                      <Avatar className="mr-2 w-8 h-8 flex-shrink-0 rounded-full">
                        {msg.senderAvatar&&<AvatarImage src={msg.senderAvatar}/>}
                        <AvatarFallback className="text-xs bg-muted text-muted-foreground rounded-full">
                          {(msg.sendMemberName || msg.sendNickName || '?')[0]}
                        </AvatarFallback>
                      </Avatar>
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2 mb-0.5">
                          <span className="text-sm font-medium text-foreground truncate">
                            {msg.sendMemberName || msg.sendNickName || `用户${msg.senderUin}`}
                          </span>
                          <span className="text-xs text-muted-foreground/50">
                            {messageTime(msg.msgTime).slice(5, 16)}
                          </span>
                        </div>
                        {msg.richContent?.forward?<ForwardPreview record={msg.richContent.forward}/>:<div className="text-sm text-foreground/80 [overflow-wrap:anywhere] leading-relaxed">
                          {msg.richContent?.media&&<LocalMediaPreview key={msg.msgId+':'+revision} hint={msg.richContent.media} onRefresh={onRefresh} refreshing={refreshing}/>}
                          {(!msg.richContent?.media||!/^\[(?:图片|动画表情|语音.*)\]$/.test(text))&&messageText(text)}
                          {title&&title!==text.trim()&&<span className="block mt-1 font-medium">{title}</span>}
                          {msg.richContent?.reply&&<span className="block mt-2 pl-3 border-l-2 border-primary/30 text-xs text-muted-foreground whitespace-pre-wrap [overflow-wrap:anywhere]">{msg.richContent.reply.sender}：<WeChatText text={msg.richContent.reply.text}/></span>}
                          {msg.richContent?.miniprogram&&<span className="block text-xs text-muted-foreground">小程序 · {msg.richContent.source_name} · {msg.richContent.miniprogram.page_path}</span>}
                        </div>}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>

        {/* Footer */}
        <div className="px-6 py-3 border-t border-black/[0.06] dark:border-white/[0.06] flex items-center justify-between flex-shrink-0">
          {/* Pagination */}
          {totalPages > 1 ? (
            <div className="flex items-center gap-1.5">
              <Button
                variant="ghost"
                size="sm"
                aria-label="上一页"
                onClick={() => void fetchMessages(currentPage - 1)}
                disabled={currentPage <= 1 || loading}
                className="rounded-full h-8 w-8 p-0"
              >
                <ChevronLeft className="w-4 h-4" />
              </Button>
              <PagePicker key={revision} page={currentPage} total={totalPages} disabled={loading} onChange={fetchMessages} />
              <Button
                variant="ghost"
                size="sm"
                aria-label="下一页"
                onClick={() => void fetchMessages(currentPage + 1)}
                disabled={!canLoadNextMessagePage(currentPage, totalPages, hasNext) || loading}
                className="rounded-full h-8 w-8 p-0"
              >
                <ChevronRight className="w-4 h-4" />
              </Button>
            </div>
          ) : (
            <div />
          )}

          {/* Actions */}
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => void refreshArchive()}
              disabled={loading||refreshing}
              title="重新连接并整理微信"
              className="rounded-full h-8 text-xs px-4"
            >
              {loading||refreshing ? <Loader size={14} className="mr-1.5" /> : <RefreshCw className="w-3.5 h-3.5 mr-1.5" />}
              {refreshing?'正在整理':'刷新'}
            </Button>
            {onExport && (
              <Button size="sm" onClick={handleExport} className="rounded-full h-8 text-xs px-4">
                <Download className="w-3.5 h-3.5 mr-1.5" />
                导出
              </Button>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
