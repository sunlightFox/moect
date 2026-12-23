import { useEffect, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogClose, DialogContent, DialogTitle, DialogTrigger, useDialogTriggerShape } from "@/components/ui/dialog"
import { cn } from "@/lib/utils"

type PreviewImage = {url?: string; notice?: string}
type LoadFullSize = () => Promise<PreviewImage>

type ImagePreviewProps = {
  src: string
  alt: string
  label?: string
  nested?: boolean
  className?: string
  thumbnailClassName: string
  loading?: "lazy" | "eager"
  loadFullSize?: LoadFullSize
}

function FullSizeImage({src, loadFullSize}: {src: string; loadFullSize: LoadFullSize}) {
  const loader = useRef(loadFullSize)
  loader.current = loadFullSize
  const [image, setImage] = useState<PreviewImage | null>(null)

  useEffect(() => {
    let active = true
    setImage(null)
    void loader.current().then(
      result => { if (active) setImage(result) },
      () => { if (active) setImage({notice: "高清图读取失败，当前显示缩略图。"}) },
    )
    return () => { active = false }
  }, [src])

  return (
    <>
      <div className="flex h-[min(66vh,36rem)] items-center justify-center overflow-hidden">
        <img src={image?.url || src} alt="放大预览" className="max-h-full max-w-full rounded-lg object-contain" />
      </div>
      <p role="status" className="mt-2 min-h-5 text-center text-xs text-muted-foreground">
        {image ? image.notice : "正在读取本机高清图…"}
      </p>
    </>
  )
}

export function ImagePreview({src, alt, label = "放大图片", nested, className, thumbnailClassName, loading, loadFullSize}: ImagePreviewProps) {
  const [triggerShape, recordTriggerShape] = useDialogTriggerShape()

  return (
    <Dialog>
      <DialogTrigger asChild>
        <button
          type="button"
          className={cn("block max-w-full cursor-zoom-in overflow-hidden rounded-xl focus-visible:outline-2 focus-visible:outline-ring", className)}
          title={label}
          aria-label={label}
          onClick={recordTriggerShape}
        >
          <img src={src} alt={alt} className={thumbnailClassName} loading={loading} />
        </button>
      </DialogTrigger>
      <DialogContent nested={nested} frosted triggerShape={triggerShape}
        className={cn("max-w-[94vw] rounded-2xl p-4", loadFullSize ? "w-[min(86vw,56rem)]" : "w-fit")} aria-describedby={undefined}>
        <DialogTitle className="sr-only">图片预览</DialogTitle>
        <div className="mb-2 flex justify-end">
          <DialogClose asChild>
            <Button variant="ghost" size="sm" className="rounded-full">关闭</Button>
          </DialogClose>
        </div>
        {loadFullSize
          ? <FullSizeImage src={src} loadFullSize={loadFullSize} />
          : <img src={src} alt="放大预览" className="max-w-[86vw] max-h-[80vh] rounded-lg object-contain" />}
      </DialogContent>
    </Dialog>
  )
}
