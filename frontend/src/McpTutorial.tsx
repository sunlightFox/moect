import {useEffect,useRef,useState} from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {Copy} from 'lucide-react'
import {Button} from '@/components/ui/button'
import {TutorialTopBar} from './AssetTutorial'
import {call} from './native'

const titleText='MCP接口教程'
type LaunchConfig={command:string;args:string[]}
const example:LaunchConfig={command:'D:/Apps/Moect/MoectMCP.exe',args:[]}

function McpConfigExample(){
  const [config,setConfig]=useState<LaunchConfig|null>()
  const [copyStatus,setCopyStatus]=useState('')

  useEffect(()=>{
    let active=true
    void call('mcp_config').then(
      result=>{if(active)setConfig(result)},
      ()=>{if(active)setConfig(null)},
    )
    return ()=>{active=false}
  },[])

  const json=JSON.stringify({mcpServers:{moect:config??example}},null,2)
  const copy=async()=>{
    try{
      await navigator.clipboard.writeText(json)
      setCopyStatus('已复制')
    }catch{
      setCopyStatus('请选中下方配置手动复制')
    }
  }

  return <div className="mt-3 rounded-xl border bg-muted/50">
    <div className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-1.5">
      <span className="text-xs font-medium">{config===undefined?'正在读取配置…':config?'本机配置':'配置示例'}</span>
      <div className="flex items-center gap-2">
        <span role="status" className="text-xs text-muted-foreground">{copyStatus}</span>
        <Button type="button" variant="ghost" size="sm" className="rounded-full" disabled={config===undefined} onClick={copy}>
          <Copy size={14}/>{config===null?'复制示例':'复制配置'}
        </Button>
      </div>
    </div>
    {config!==undefined&&<pre className="select-text overflow-x-auto whitespace-pre-wrap break-all px-4 py-3 text-xs leading-relaxed"><code>{json}</code></pre>}
    {config===null&&<p className="px-4 pb-3 text-xs text-muted-foreground">未找到本机启动程序。使用示例时，把路径换成实际的 MoectMCP.exe 路径。</p>}
  </div>
}

export function McpTutorial({open,onOpenChange}:{open:boolean;onOpenChange:(open:boolean)=>void}){
  const title=useRef<HTMLHeadingElement>(null)
  useEffect(()=>()=>onOpenChange(false),[onOpenChange])
  return <Dialog.Root open={open} onOpenChange={onOpenChange}>
    <Dialog.Trigger asChild><Button variant="outline" className="rounded-full">{titleText}</Button></Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Content className="asset-tutorial" onOpenAutoFocus={event=>{event.preventDefault();title.current?.focus()}}>
        <TutorialTopBar label="使用帮助"/>
        <main className="tutorial-main">
          <div className="mx-auto max-w-[780px]">
            <div className="tutorial-hero">
              <Dialog.Title ref={title} tabIndex={-1}>{titleText}</Dialog.Title>
              <Dialog.Description>让你的 AI 助手读取 Moect 的本地聊天快照，直接查询和总结聊天内容。</Dialog.Description>
            </div>
            <ol className="list-decimal space-y-4 pl-6 text-[13px] leading-relaxed marker:font-semibold marker:text-primary">
              <li>
                <h3 className="mb-1 text-sm font-semibold">在 Moect 准备聊天记录</h3>
                <p className="text-muted-foreground">连接微信并等整理完成，或打开已有备份。想读取更新的消息时，回到 Moect 点「重新连接并整理」。</p>
              </li>
              <li>
                <h3 className="mb-1 text-sm font-semibold">在 AI 客户端添加 MCP</h3>
                <p className="text-muted-foreground">在客户端的 MCP 设置里添加服务 <code>moect</code>，连接方式选本地标准输入输出（stdio）。支持 JSON 配置的客户端可用下方配置。若客户端要求分开填写，把 <code>command</code> 填到命令栏，再把 <code>args</code> 里的参数按顺序逐个添加。</p>
                <McpConfigExample/>
              </li>
              <li>
                <h3 className="mb-1 text-sm font-semibold">让 AI 试着读一段聊天</h3>
                <p className="text-muted-foreground">确认客户端已启用 <code>list_conversations</code> 和 <code>read_messages</code>，然后试着问「帮我从项目群找出最近一周确定的事项和待办」。</p>
              </li>
            </ol>
            <aside className="mt-5 rounded-xl border bg-card px-4 py-3 text-xs leading-relaxed text-muted-foreground">
              <h3 className="mb-1 text-sm font-semibold text-foreground">控制 AI 能读到的内容</h3>
              <p>MCP 只读。只开放指定会话时，在 <code>args</code> 中为每个会话添加一组 <code>"--session", "会话 ID"</code>。如果使用的是在线模型，客户端可能会把读到的聊天文本发给模型服务。</p>
            </aside>
          </div>
        </main>
        <footer className="tutorial-footer justify-end">
          <Dialog.Close asChild><Button className="rounded-full px-6">返回设置</Button></Dialog.Close>
        </footer>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}
