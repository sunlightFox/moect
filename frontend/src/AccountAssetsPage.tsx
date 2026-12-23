import {ArchiveOptions,useArchivePreferences} from './ArchiveOptions'
import {useEffect,useMemo,useRef,useState} from 'react'
import {Download,RefreshCw,Sticker,Images,Check,BookOpen,KeyRound} from 'lucide-react'
import {Button} from '@/components/ui/button'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import {Dialog,DialogContent,DialogTitle,useDialogTriggerShape} from '@/components/ui/dialog'
import {DateRangePicker} from '@/components/ui/date-range-picker'
import {PagePicker} from '@/components/ui/page-picker'
import {ImagePreview} from '@/components/ui/image-preview'
import {Loader} from '@/components/ui/loader'
import {toast} from '@/components/ui/toast'
import {call} from './native'
import {AssetTutorial,useAssetTutorial} from './AssetTutorial'
import {DismissibleHelp} from './DismissibleHelp'
import {WeChatText} from './WeChatText'

type Props={kind:'stickers'|'moments';library:any;busy:boolean;timelineHelpHidden:boolean;onHideTimelineHelp:()=>Promise<void>;onConnect:()=>void;onExportQueued:()=>void;onRefreshQueued:()=>void;onRecoverImages:()=>void;onTutorialChange?:(open:boolean)=>void}
const field='h-9 rounded-full bg-black/[0.04] dark:bg-white/[0.06] px-3 text-[13px] border-0 outline-none min-w-0'
const momentAuthorHelp='列表包含本机朋友圈缓存中出现的账号，重名时请选择具体 UID'

export function AccountAssetsPage({kind,library,busy,timelineHelpHidden,onHideTimelineHelp,onConnect,onExportQueued,onRefreshQueued,onRecoverImages,onTutorialChange}:Props){
  const tutorial=useAssetTutorial(kind)
  useEffect(()=>{onTutorialChange?.(tutorial.open);return()=>onTutorialChange?.(false)},[tutorial.open,onTutorialChange])
  const packaging=useArchivePreferences(true)
  const [moreSettings,setMoreSettings]=useState(false)
  const [settingsTriggerShape,recordSettingsTriggerShape]=useDialogTriggerShape()
  const [settingsSaving,setSettingsSaving]=useState(false)
  const [loaded,setLoaded]=useState<any>(null),[loading,setLoading]=useState(false),[submitting,setSubmitting]=useState(false),[error,setError]=useState('')
  const [selected,setSelected]=useState<Set<string>>(new Set()),[download,setDownload]=useState(true)
  const [images,setImages]=useState(true),[videos,setVideos]=useState(true),[start,setStart]=useState(''),[end,setEnd]=useState('')
  const [momentScope,setMomentScope]=useState<'self'|'timeline'|'account'>('self'),[authorInput,setAuthorInput]=useState(''),[authors,setAuthors]=useState<any[]>([])
  const sticker=kind==='stickers',Icon=sticker?Sticker:Images
  useEffect(()=>{
    setMomentScope('self');setAuthorInput('');setAuthors([]);setStart('');setEnd('')
  },[library?.profile?.wxid,library?.demo])
  const assetsRevision=library?.assets_revision
  const filters=useMemo(()=>({kind,scope:momentScope,authorId:authorInput,start,end,assetsRevision}),
    [kind,momentScope,authorInput,start,end,assetsRevision])
  // Keep the last page during thumbnail refreshes, never across a filter change.
  const data=loaded?.filters===filters?loaded:null
  const [all,setAll]=useState(true)
  const [target,setTarget]=useState<{filters:typeof filters;page:number;revision:string}>()
  const turn=target?.filters===filters?target:null
  const listTop=useRef<HTMLDivElement>(null)
  const thumbnails=useRef(Promise.resolve())
  const recent=useMemo(()=>new Map<string,any[]>(),[filters,library?.data_revision])
  const goToPage=(page:number)=>{
    if(loading||submitting||page===data.page||page<1||page>data.pages)return
    setTarget({filters,page,revision:data.revision})
  }
  useEffect(()=>{
    let stopped=false
    setError('');setLoading(true)
    if(!sticker&&start&&end&&start>end){setError('结束日期不能早于开始日期');setLoading(false);return}
    const timer=setTimeout(()=>{
      const request={...filters,page:turn?.page??1}
      call('account_assets',sticker?request:{...request,deferThumbnails:true}).then(result=>{
        if(stopped)return
        if(turn&&turn.revision!==result.revision)throw new Error('朋友圈快照已变化，请重新加载列表后再选择。')
        const key=result.revision+':'+result.page
        const cached=result.pendingThumbnails&&recent.get(key)
        const view=cached?{...result,filters,posts:cached,pendingThumbnails:false}:{...result,filters}
        setLoaded(view)
        if(view.pendingThumbnails){
          // Only one image request at a time. Skip queued pages the user already left.
          thumbnails.current=thumbnails.current.then(async()=>{
            if(stopped)return
            let posts=recent.get(key)
            if(!posts){
              const full=await call('account_assets',{...request,momentRevision:result.revision}).catch(()=>null)
              if(full&&full.revision===result.revision&&full.page===result.page){
                posts=full.posts
                recent.set(key,full.posts)
                if(recent.size>4)recent.delete(recent.keys().next().value!)
              }
            }
            if(!stopped)setLoaded((current:any)=>current===view
              ?{...view,posts:posts??view.posts,pendingThumbnails:false,thumbnailError:!posts}:current)
          })
        }
        if(sticker){
          const ids=(result.groups||[]).filter((g:any)=>g.count>0).map((g:any)=>g.id)
          setSelected(new Set(loaded?.total ? ids.filter((id:string)=>selected.has(id)) : ids))
        }else {
          // Image recovery reloads thumbnails without changing the underlying posts.
          if(!data||data.revision!==result.revision){setSelected(new Set());setAll(true)}
          setAuthors(result.authors||[])
        }
        if(turn)listTop.current?.scrollIntoView({block:'nearest'})
      }).catch(e=>{if(!stopped)setError(e.message)}).finally(()=>{if(!stopped)setLoading(false)})
    },sticker||turn?0:250)
    return()=>{stopped=true;clearTimeout(timer)}
  },[filters,turn,sticker?null:library?.data_revision])
  // As in Favorites, store only exceptions when all filtered records are selected.
  const chosen=all?Math.max(0,(data?.count||0)-selected.size):selected.size
  const isChosen=(id:string)=>all!==selected.has(id)
  const count=useMemo(()=>(data?.groups||[]).filter((g:any)=>selected.has(g.id)).reduce((n:number,g:any)=>n+g.count,0),[data,selected])
  const refresh=async()=>{setSubmitting(true);try{await call('refresh_assets',{assetsRevision});toast.info('正在刷新表情包和朋友圈快照');onRefreshQueued()}catch(e){toast.error('刷新未完成',{description:(e as Error).message})}finally{setSubmitting(false)}}
  const cacheStickers=async()=>{setSubmitting(true);try{await call('refresh_assets',{kind:'stickers',assetsRevision,groups:[...selected]});toast.info('正在缓存所选表情资源');onRefreshQueued()}catch(e){toast.error('缓存未完成',{description:(e as Error).message})}finally{setSubmitting(false)}}
  const exportSelected=async()=>{
    if(!sticker&&start&&end&&start>end){toast.warning('结束日期不能早于开始日期');return}
    setSubmitting(true)
    try{
      await packaging.flush()
      const options=sticker?{groups:[...selected],download}:{
        momentRevision:data.revision,selectedCount:chosen,ids:all?null:[...selected],exclude_ids:all?[...selected]:[],
        includeImages:images,includeVideos:videos,
      }
      await call('export_account',{...filters,...options,archiveZip:packaging.zip,archiveEncrypt:packaging.encrypt,
        ...(packaging.password?{archivePassword:packaging.password}:{})})
      onExportQueued()
    }
    catch(e){toast.error('无法创建导出任务',{description:(e as Error).message})}finally{setSubmitting(false)}
  }
  const closeMoreSettings=async()=>{
    setSettingsSaving(true)
    try{
      await packaging.savePassword()
      packaging.setPassword('')
    }catch(e){
      toast.error('设置保存失败',{description:(e as Error).message})
    }finally{
      setMoreSettings(false)
      setSettingsSaving(false)
    }
  }
  const toggle=(id:string)=>setSelected(previous=>{const result=new Set(previous);result.has(id)?result.delete(id):result.add(id);return result})
  return <><AssetTutorial kind={kind} open={tutorial.open} onClose={tutorial.close}/><div className="page-shell asset-page space-y-6">
    <div className="asset-heading flex items-start justify-between gap-4"><div className="space-y-1.5"><h2 className="text-lg font-semibold flex items-center gap-2"><Icon className="w-5 h-5 text-primary"/>{sticker?'表情包':'朋友圈'}</h2></div>
      <div className="flex flex-wrap items-center justify-end gap-2"><Button size="sm" variant="ghost" className="rounded-full" onClick={tutorial.show}><BookOpen className="w-3.5 h-3.5 mr-1.5"/>新手教程</Button>{!sticker&&<Button size="sm" variant="outline" className="rounded-full" onClick={onRecoverImages} disabled={!library?.live||busy||submitting}><KeyRound className="w-3.5 h-3.5 mr-1.5"/>恢复图片读取</Button>}<Button id={kind+'-refresh-resources'} size="sm" variant="outline" className="rounded-full" onClick={refresh} disabled={!library?.live||busy||submitting}><RefreshCw className="w-3.5 h-3.5 mr-1.5"/>{busy?'正在整理':'刷新资源快照'}</Button></div>
    </div>
    {!library||library.demo?<div className="rounded-xl bg-primary/5 p-5 space-y-3"><p className="text-sm">请先连接真实微信账号。</p><Button className="rounded-full" onClick={onConnect}>连接微信</Button></div>:<>
      {!sticker&&<div className="rounded-xl border border-border/70 p-5 space-y-4">
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label="朋友圈筛选">
          <DateRangePicker className="min-w-0 max-w-full" startTime={start} endTime={end} onChange={(s,e)=>{setStart(s);setEnd(e)}} emptyLabel="选择时间范围"/>
          {([['self','我的朋友圈'],['timeline','公共朋友圈'],['account','指定账号']] as const).map(([id,label])=><Button key={id} size="sm" className="rounded-full" variant={momentScope===id?'default':'outline'} aria-pressed={momentScope===id} onClick={()=>setMomentScope(id)}>{label}</Button>)}
        </div>
        {momentScope==='account'&&<div className="space-y-2">
          <label className="block text-[13px] text-muted-foreground" htmlFor="moment-author">选择或填写微信账号</label>
          <input id="moment-author" list="moment-author-options" className={field+' w-full'}
            placeholder={`UID、微信号或可唯一匹配的昵称（${momentAuthorHelp}）`} title={momentAuthorHelp} aria-describedby="moment-author-help"
            value={authorInput} onChange={e=>setAuthorInput(e.target.value)}/>
          <span id="moment-author-help" className="sr-only">{momentAuthorHelp}</span>
          <datalist id="moment-author-options">{authors.map(author=><option key={author.uid} value={author.uid} label={author.name+' · '+author.uid}/>)}</datalist>
        </div>}
        {momentScope==='timeline'&&!timelineHelpHidden&&
          <DismissibleHelp dismissLabel="不再显示公共朋友圈说明" onDismiss={onHideTimelineHelp}>
            导出当前账号平时可读取、已缓存在本机的朋友圈动态；包含浏览账号主页时产生的缓存，不等于云端全部历史。
          </DismissibleHelp>}
      </div>}
      {loading&&!data?<div className="flex items-center gap-3 py-12 text-sm text-muted-foreground"><Loader size={18}/>正在读取本机资源列表…</div>:error?<div role="alert" className="flex items-center gap-3 rounded-xl border border-destructive/20 p-5 text-sm text-muted-foreground">
        {error}{turn&&<Button size="sm" variant="outline" onClick={()=>setTarget(undefined)}>重新加载列表</Button>}
      </div>:<>
        {!data?.available?<div className="rounded-xl border border-border/70 p-5 space-y-2"><p className="text-sm font-medium">尚无可读取的{sticker?'表情包':'朋友圈'}缓存</p><p className="text-[13px] text-muted-foreground">{sticker?'请在微信打开表情面板及相应专辑，然后刷新资源快照。':'请在微信浏览相应的朋友圈时间线或账号主页，再刷新资源快照。'}</p></div>:sticker?<>
          <div className="flex items-center justify-between"><p className="text-sm font-medium">{data.groups.length} 个分类 · 共 {data.total} 张 · 已选择 {count} 张</p><Button size="sm" variant="ghost" className="rounded-full" onClick={()=>setSelected(selected.size?new Set():new Set(data.groups.filter((g:any)=>g.count>0).map((g:any)=>g.id)))}>{selected.size?'取消全选':'全选'}</Button></div>
          <div className="sticker-category-grid">{data.groups.map((group:any)=><button key={group.id} type="button" onClick={()=>toggle(group.id)} disabled={!group.count} aria-pressed={selected.has(group.id)} className={`p-4 text-left rounded-xl border transition-colors disabled:opacity-45 ${selected.has(group.id)?'bg-primary/5 border-primary/35':'border-border/70 hover:bg-accent/50'}`}>
            <div className="flex items-center gap-2.5"><div className={`w-7 h-7 rounded-full grid place-items-center shrink-0 ${selected.has(group.id)?'bg-primary text-primary-foreground':'bg-muted text-muted-foreground'}`}>{selected.has(group.id)?<Check className="w-4 h-4"/>:<Sticker className="w-4 h-4"/>}</div><div className="min-w-0"><p className="text-[13px] font-medium truncate" title={group.name}>{group.name}</p><p className="text-xs text-muted-foreground mt-1">{group.count?group.count+' 张表情':'尚未缓存专辑成员'}</p></div></div>
          </button>)}</div>
          <div className="text-[13px] text-muted-foreground">
            <SelectionCheckbox label="尝试下载本机尚未缓存的表情资源" showLabel checked={download} onCheckedChange={setDownload}/>
          </div>
          <div className="flex flex-wrap gap-2"><Button variant="outline" className="rounded-full" disabled={!library?.live||!count||busy||submitting} onClick={cacheStickers}><RefreshCw className="w-4 h-4 mr-2"/>缓存所选表情资源</Button><Button className="rounded-full" disabled={!count||submitting||busy||!packaging.loaded} onClick={exportSelected}><Download className="w-4 h-4 mr-2"/>导出所选分类</Button><Button variant="outline" className="rounded-full" disabled={!packaging.loaded||submitting||busy} onClick={event=>{recordSettingsTriggerShape(event);setMoreSettings(true)}}>更多设置</Button></div>
        </>:<>
          <div className="flex flex-wrap items-center gap-2"><p className="text-sm font-medium">{data.selection?.label||'朋友圈'} · {start||end?'所选时间内':'本地已缓存'} {data.count} 条记录</p>{data.unparsed>0&&<span className="text-xs text-muted-foreground">其中 {data.unparsed} 条结构暂未解析</span>}</div>
          <div ref={listTop} className="rounded-xl border border-border/70 p-5">
            <div className="flex flex-wrap items-center gap-2">
              <Button className="rounded-full" disabled={busy||!chosen||submitting||loading||!packaging.loaded||momentScope==='account'&&!authorInput.trim()} onClick={exportSelected}><Download className="w-4 h-4 mr-2"/>导出所选朋友圈</Button>
              <Button variant="outline" className="rounded-full shrink-0" disabled={!packaging.loaded||submitting||busy} onClick={event=>{recordSettingsTriggerShape(event);setMoreSettings(true)}}>更多设置</Button>
              <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 ps-3 text-[13px] text-muted-foreground">
                <SelectionCheckbox label="导出图片" showLabel checked={images} onCheckedChange={setImages}/>
                <SelectionCheckbox label="导出本地视频" showLabel checked={videos} onCheckedChange={setVideos}/>
              </div>
            </div>
          </div>
          {data.posts?.length>0&&<>
            <div className="moments-selection sticky top-0 z-10 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl bg-background/90 px-4 py-1.5 backdrop-blur-xl text-[13px]">
              <SelectionCheckbox label="全选" title="选择当前筛选范围内的全部朋友圈，包含其他页" showLabel
                checked={chosen>0&&chosen<data.count?'mixed':chosen===data.count} disabled={loading||submitting}
                onCheckedChange={checked=>{setAll(checked);setSelected(new Set())}}/>
              <span className="text-muted-foreground tabular-nums" aria-live="polite">已选 {chosen} / {data.count} 条</span>
              {loading&&<Loader size={14}/>}
              {data.pages>1&&<nav aria-label="朋友圈分页" className="ml-auto flex items-center gap-1">
                <Button size="sm" variant="ghost" disabled={loading||submitting||data.page<=1} onClick={()=>goToPage(data.page-1)}>上一页</Button>
                <PagePicker page={data.page} total={data.pages} onChange={goToPage} disabled={loading||submitting}/>
                <Button size="sm" variant="ghost" disabled={loading||submitting||data.page>=data.pages} onClick={()=>goToPage(data.page+1)}>下一页</Button>
              </nav>}
            </div>
            <div className="moments-preview-grid" aria-busy={loading}>
              {data.posts.map((post:any)=>(
                <article key={post.key??post.id} className="min-w-0 space-y-2 rounded-xl bg-muted/35 p-4">
                  <div className="flex items-center gap-2">
                    <SelectionCheckbox label={'选择朋友圈 '+(post.author_name||post.author)+' '+(post.text||post.title||post.id).slice(0,32)}
                      checked={isChosen(post.key)} disabled={loading||submitting} onCheckedChange={()=>toggle(post.key)}/>
                    <p className="min-w-0 text-xs text-muted-foreground [overflow-wrap:anywhere]">
                      <span className="mr-2 font-medium" title={post.author}>{post.author_name||post.author}</span>
                      {post.create_time?new Date(post.create_time*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}):'时间待解析'}
                    </p>
                  </div>
                  {post.thumbnails?.length>0&&(
                    <div className="grid max-w-[330px] grid-cols-3 gap-1">
                      {post.thumbnails.slice(0,9).map((src:string,index:number)=>(
                        <ImagePreview key={index} src={src} alt="朋友圈图片" label={`放大朋友圈图片 ${index+1}`}
                          className="rounded-sm" thumbnailClassName="aspect-square w-full object-cover" loading="lazy"
                          loadFullSize={post.thumbnail_refs?.[index] ? ()=>call('preview_media',{kind:'moment_image',assetsRevision,...post.thumbnail_refs[index]}) : undefined}/>
                      ))}
                    </div>
                  )}
                  {!data.pendingThumbnails&&post.image_count>(post.thumbnails?.length||0)&&(
                    <p className="text-xs text-muted-foreground">
                      {data.thumbnailError?'缩略图加载失败，请刷新后重试。':post.media_status?.includes('encrypted')
                        ?'本地图片已缓存但尚未解密，请点击上方“恢复图片读取”。'
                        :`另有 ${post.image_count-(post.thumbnails?.length||0)} 张图片未预览，可先恢复图片读取；本地未缓存的内容需在微信打开后刷新。`}
                    </p>
                  )}
                  <p className="line-clamp-4 whitespace-pre-wrap break-words text-[13px] [overflow-wrap:anywhere]">
                    <WeChatText text={post.text||post.title||(post.status==='unsupported'?'本条缓存结构暂未解析':'图片或视频动态')}/>
                  </p>
                </article>
              ))}
            </div>
          </>}
        </>}
      </>}
    </>}
  </div>
  <Dialog open={moreSettings} onOpenChange={open=>{if(!open&&!settingsSaving)void closeMoreSettings()}}>
    <DialogContent frosted triggerShape={settingsTriggerShape} className="max-h-[calc(100vh-48px)]" scrollAreaClassName="p-6 space-y-5">
      <DialogTitle>更多设置</DialogTitle>
      <ArchiveOptions model={packaging} disabled={submitting||busy||settingsSaving}/>
      <div className="flex justify-end">
        <Button className="rounded-full" disabled={settingsSaving} onClick={()=>void closeMoreSettings()}>完成</Button>
      </div>
    </DialogContent>
  </Dialog></>
}
