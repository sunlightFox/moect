import { useEffect, useRef, useState } from "react";
import { call } from "./native";
import { Button } from "@/components/ui/button";
import { ImagePreview } from "@/components/ui/image-preview";

let queue: Promise<any> = Promise.resolve();

export function LocalMediaPreview({ hint, onRefresh, refreshing=false }: { hint: any;onRefresh?:()=>Promise<boolean|void>;refreshing?:boolean }) {
  const holder = useRef<HTMLDivElement>(null);
  const [result, setResult] = useState<any>(null),
    [attempt, setAttempt] = useState(0),
    [recoveryRevision, setRecoveryRevision] = useState(0);
  useEffect(() => {
    const recovered = () => {
      setAttempt(0);
      setRecoveryRevision((value) => value + 1);
    };
    window.addEventListener("moect-media-recovered", recovered);
    return () => window.removeEventListener("moect-media-recovered", recovered);
  }, []);
  useEffect(() => {
    let cancelled = false,
      started = false;
    setResult(null);
    const start = () => {
      if (started) return;
      started = true;
      const job = queue
        .catch(() => {})
        .then(() => {
          if (cancelled) throw new Error("cancelled");
          return call("preview_media", { ...hint, retry: attempt > 0 });
        });
      queue = job.then(
        () => undefined,
        () => undefined,
      );
      job
        .then((value) => {
          if (!cancelled) setResult(value);
        })
        .catch((error) => {
          if (!cancelled) setResult({ notice: error.message });
        });
    };
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          observer.disconnect();
          start();
        }
      },
      { rootMargin: "120px" },
    );
    if (holder.current) observer.observe(holder.current);
    return () => {
      cancelled = true;
      observer.disconnect();
    };
  }, [hint.session, hint.shard, hint.local_id, hint.server_id, attempt, recoveryRevision]);
  return (
    <div ref={holder} className="mt-2 min-h-10 max-w-full">
      {!result && (
        <div className="rounded-xl bg-muted/50 px-4 py-5 text-xs text-muted-foreground">
          正在读取本地{hint.kind === "file" ? "音频" : hint.kind === "voice" ? "语音" : "图片 / 表情"}…
        </div>
      )}
      {result?.url && result.kind === "image" && (
        <ImagePreview
          src={result.url}
          alt={hint.kind === "emoji" ? "微信表情" : "微信图片"}
          thumbnailClassName={hint.kind === "emoji" ? "max-w-40 max-h-40 object-contain" : "max-w-full max-h-80 object-contain"}
          nested
        />
      )}
      {result?.url && result.kind === "audio" && (
        <audio
          controls
          preload="metadata"
          src={result.url}
          className="max-w-full"
          onError={() => setResult({ notice: "无法播放这个音频，请导出后查看。" })}
        />
      )}
      {result?.notice && (
        <p className="mt-1 text-xs text-muted-foreground whitespace-pre-wrap">
          {result.notice}
        </p>
      )}
      {result && !result.url && (
        <Button
          variant="ghost"
          size="sm"
          className="mt-1 text-xs"
          disabled={refreshing}
          onClick={async()=>{
            if(hint.kind==='voice'&&onRefresh){
              const pending=await onRefresh()
              if(pending)return
            }
            setAttempt((value)=>value+1)
          }}
        >
          重试读取
        </Button>
      )}
    </div>
  );
}
