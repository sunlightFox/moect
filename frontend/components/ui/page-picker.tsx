"use client"

import { useLayoutEffect, useRef, useState } from "react"
import * as Popover from "@radix-ui/react-popover"
import { ChevronDown } from "lucide-react"
import { Button } from "./button"

type PagePickerProps = {
  page: number
  total: number
  disabled?: boolean
  onChange: (page: number) => void
}

const rowHeight = 36

function PageChoices({ page, total, onChange }: PagePickerProps) {
  const [text, setText] = useState("")
  const target = /^\d+$/.test(text.trim()) ? Number(text) : 0
  const valid = target >= 1 && target <= total
  const grid = useRef<HTMLDivElement>(null)
  const columns = total > 99999 ? 3 : 5
  const rows = Math.ceil(total / columns)
  const current = Math.floor((page - 1) / columns)
  const [row, setRow] = useState(Math.max(0, current - 2))
  useLayoutEffect(() => {
    const list = grid.current!
    // Radix can reduce the available height after placing the popup.
    let height = 0
    const center = () => {
      if (height === list.clientHeight) return
      height = list.clientHeight
      list.scrollTop = (current + 0.5) * rowHeight - height / 2
    }
    center()
    const resize = new ResizeObserver(center)
    resize.observe(list)
    return () => resize.disconnect()
  }, [current])

  // Keep the five visible rows and a small buffer, even for very large sessions.
  const first = Math.max(0, row - 2)
  const count = Math.min(10 * columns, total - first * columns)
  const step: Record<string, number> = {ArrowLeft:-1, ArrowRight:1, ArrowUp:-columns, ArrowDown:columns}
  return <>
    <form className="flex items-center gap-2" onSubmit={e => {
      e.preventDefault()
      if (valid) onChange(target)
    }}>
      <label className="flex min-w-0 flex-1 items-center gap-1 rounded-full bg-muted/70 px-3 h-8 focus-within:ring-2 focus-within:ring-primary/40">
        <input aria-label="输入页码" inputMode="numeric" placeholder="输入页码" value={text}
          aria-invalid={!!text && !valid} autoComplete="off" onChange={e => setText(e.target.value)}
          className="min-w-0 flex-1 bg-transparent outline-none aria-invalid:text-destructive" />
        <span className="whitespace-nowrap text-muted-foreground">/ {total}</span>
      </label>
      <Button type="submit" size="sm" disabled={!valid} className="text-xs">跳转</Button>
    </form>
    <div ref={grid} role="group" aria-label="可选页码" className="mt-2 min-h-0 overflow-y-auto overscroll-contain" style={{maxHeight: 5 * rowHeight}}
      onScroll={e => setRow(Math.floor(e.currentTarget.scrollTop / rowHeight))}>
      <div className="grid content-start items-center gap-x-1" style={{
        height: rows * rowHeight, paddingTop: first * rowHeight, gridAutoRows: rowHeight,
        gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
      }}>
        {Array.from({length: count}, (_, i) => {
          const n = first * columns + i + 1
          return <Button key={n} type="button" size="sm" variant={n === page ? "default" : "ghost"}
            className="h-7 px-0 text-xs focus-visible:ring-inset" aria-current={n === page ? "page" : undefined}
            tabIndex={n > row * columns && n <= (row + 5) * columns ? 0 : -1}
            onKeyDown={event => {
              const delta = step[event.key]
              if (!delta) return
              event.preventDefault()
              const list = grid.current!
              list.querySelector<HTMLButtonElement>(`[data-page="${n + delta}"]`)?.focus()
              setRow(Math.floor(list.scrollTop / rowHeight))
            }}
            data-page={n} aria-label={`第 ${n} 页`} onClick={() => onChange(n)}>{n}</Button>
        })}
      </div>
    </div>
  </>
}

export function PagePicker({page, total, disabled, onChange}: PagePickerProps) {
  const [open, setOpen] = useState(false)
  return <Popover.Root open={open} onOpenChange={setOpen} modal>
    <Popover.Trigger type="button" disabled={disabled} title="选择页码"
      aria-label={`选择页码，当前第 ${page} 页，共 ${total} 页`} className="pill-trigger tabular-nums">
      {page} / {total}<ChevronDown className="pill-trigger-chevron size-3.5" />
    </Popover.Trigger>
    <Popover.Portal>
      <Popover.Content aria-label="选择页码" side="top" sideOffset={8} collisionPadding={12}
        className="task-size-popover task-resource-popover frosted-surface z-[105] flex w-72 max-h-[var(--radix-popover-content-available-height)] flex-col rounded-2xl p-3 text-xs tabular-nums text-popover-foreground">
        <PageChoices page={page} total={total} onChange={n => {
          setOpen(false)
          if (n !== page && !disabled) onChange(n)
        }}/>
      </Popover.Content>
    </Popover.Portal>
  </Popover.Root>
}
