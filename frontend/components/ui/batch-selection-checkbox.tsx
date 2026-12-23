"use client"

import { cn } from "@/lib/utils"
import { Check, Minus } from "lucide-react"

interface SelectionCheckboxProps {
  checked: boolean | "mixed"
  label: string
  disabled?: boolean
  title?: string
  showLabel?: boolean
  children?: React.ReactNode
  // Omit the handler when the entire parent row already handles selection.
  onCheckedChange?: (checked: boolean) => void
}

export function SelectionCheckbox({ checked, label, disabled, title, showLabel, children, onCheckedChange }: SelectionCheckboxProps) {
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      title={title}
      className={cn("selection-checkbox", showLabel && "selection-checkbox-labeled", children && "selection-checkbox-row")}
      onClick={onCheckedChange && ((event) => {
        event.stopPropagation()
        onCheckedChange(checked !== true)
      })}
    >
      <span className="selection-checkbox-mark" aria-hidden="true">
        {checked === "mixed" ? <Minus size={14} strokeWidth={2.5} /> : <Check size={14} strokeWidth={2.5} />}
      </span>
      {children ?? (showLabel && <span>{label}</span>)}
    </button>
  )
}

export function BatchSelectionCheckbox({ visible, className, ...props }: SelectionCheckboxProps & {
  visible: boolean
  className?: string
}) {
  return (
    <div className={cn("batch-selection-slot", className)} data-visible={visible} inert={!visible}>
      <SelectionCheckbox {...props} />
    </div>
  )
}
