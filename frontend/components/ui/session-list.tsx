"use client"

import { Fragment, memo, useCallback, useEffect, useRef, type ReactNode } from "react"
import { motion, AnimatePresence } from "framer-motion"
import { BatchSelectionCheckbox } from "@/components/ui/batch-selection-checkbox"
import { Button } from "./button"
import { Input } from "./input"
import { Avatar, AvatarFallback, AvatarImage } from "./avatar"

import {
  Search,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  ArrowUpNarrowWide,
  ArrowDownWideNarrow,
  X,
  Filter,
} from "lucide-react"
import { PillDropdown } from "./pill-dropdown"
import type { Group, Friend } from "@/types/api"
import {
  useSessionFilter,
  PAGE_SIZE_OPTIONS,
  type SessionItem,
  type SessionType,
  type SortField,
  type SortOrder,
} from "@/hooks/use-session-filter"
import {
  formatCompactCount,
  formatRelativeFromNow,
  type SessionTaskStats,
} from "@/lib/session-sort"

import { specialKindLabel } from "@/lib/special-contacts"

const EMPTY_SELECTED_ITEMS = new Set<string>()

/** 会话元信息之间的细分隔线（取代旧的中点分隔符，统一列表分隔样式）。 */
const META_DIVIDER = <span aria-hidden className="h-2.5 w-px shrink-0 bg-current opacity-20" />

/**
 * 渲染会话行的元信息（成员数 / 标识 / 备注 / 最近活跃 / 已导出），用细分隔线连接。
 * 标识优先显示 QQ 号；设备 / 临时会话等没有 QQ 号时用灰色标签，避免暴露 uid 或裸露的 0。
 */
function renderMetaParts(item: SessionItem, group: Group | null, friend: Friend | null): ReactNode {
  const parts: ReactNode[] = []

  if (group) {
    if (group.memberCount > 0) parts.push(<span key="members">{group.memberCount} 成员</span>)
    parts.push(<span key="id" className="font-mono truncate">{group.groupCode}</span>)
  } else if (friend) {
    const uin = friend.uin > 0 ? String(friend.uin) : ""
    if (uin) {
      parts.push(<span key="id" className="font-mono truncate">{uin}</span>)
    } else if (friend.isSpecial) {
      parts.push(
        <span
          key="kind"
          className="inline-flex items-center rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground/70"
        >
          {specialKindLabel(friend.specialKind)}
        </span>,
      )
    }
  }

  if (item.subName) {
    parts.push(<span key="sub" className="truncate">{item.subName}</span>)
  }
  // Issue #344: 最近一条消息时间 / 已导出消息累计；无数据不渲染，避免噪声。
  if (item.lastMessageTime) {
    parts.push(
      <span key="time" title={item.lastMessageTime} className="truncate">
        {formatRelativeFromNow(item.lastMessageTime)}
      </span>,
    )
  }
  if (item.exportedMessageCount) {
    parts.push(
      <span key="exported" className="truncate">
        已导出 {formatCompactCount(item.exportedMessageCount)} 条
      </span>,
    )
  }

  return parts.map((part, index) => (
    <Fragment key={index}>
      {index > 0 && META_DIVIDER}
      {part}
    </Fragment>
  ))
}

export interface SessionListProps {
  sortPreference?: {field:SortField;order:SortOrder}
  onSortPreferenceChange?: (value:{field:SortField;order:SortOrder})=>void
  groups: Group[]
  friends: Friend[]
  batchMode?: boolean
  selectedItems?: Set<string>
  /**
   * Issue #344: peerUid (group.groupCode / friend.uid) → 最近一条消息 ISO 时间。
   * 供「按最近活跃」排序 / 列表徽标显示。
   */
  recentActivityMap?: Record<string, string | undefined>
  taskStatsMap?: Record<string, SessionTaskStats | undefined>
  onToggleBatchMode?: () => void
  onSelectAll?: (filteredIds?: Set<string>) => void
  onClearSelection?: () => void
  onHideSelected?: (event: React.MouseEvent<HTMLButtonElement>) => void
  hasHiddenSessions?: boolean
  onToggleItem?: (type: 'group' | 'friend', id: string) => void
  /**
   * Issue #344: shift+click 区间多选 / 区间反选 用的批量增删接口。
   * 不传时会退化成逐项调用 onToggleItem，行为不变。
   */
  onSelectMany?: (ids: Set<string>, mode: 'add' | 'remove') => void
  onOpenBatchExportDialog?: (event: React.MouseEvent<HTMLButtonElement>) => void
  canRestoreLastExport?: boolean
  onRestoreLastExport?: () => Promise<boolean>
  onCancelRestore?: () => void
  onPreviewChat?: (id: string, event: React.SyntheticEvent<HTMLElement>) => void
  onExportChat?: (id: string, event: React.MouseEvent<HTMLElement>) => void
}


const selectionAction = "px-2 py-1.5 text-[13px] text-muted-foreground hover:text-foreground rounded-full hover:bg-black/[0.04] dark:hover:bg-white/[0.06] transition-colors disabled:opacity-40"

function SessionListComponent({
  sortPreference,
  onSortPreferenceChange,
  groups,
  friends,
  batchMode = false,
  selectedItems = EMPTY_SELECTED_ITEMS,
  recentActivityMap,
  taskStatsMap,
  onToggleBatchMode,
  onSelectAll,
  onClearSelection,
  onHideSelected,
  hasHiddenSessions,
  onToggleItem,
  onSelectMany,
  onOpenBatchExportDialog,
  canRestoreLastExport,
  onRestoreLastExport,
  onCancelRestore,
  onPreviewChat,
  onExportChat,
}: SessionListProps) {
  const {
    search,
    type,
    sortField,
    sortOrder,
    page,
    pageSize,
    setSearch,
    setType,
    setSortField,
    setSortOrder,
    setPage,
    setPageSize,
    resetFilters,
    filteredItems,
    paginatedItems,
    totalItems,
    totalPages,
    hasNextPage,
    hasPrevPage,
    groupCount,
    friendCount,
    officialCount,
    otherCount,
  } = useSessionFilter(groups, friends, {
    sortPreference,
    onSortPreferenceChange,
    recentActivityMap,
    taskStatsMap,
  })

  const searchInputRef = useRef<HTMLInputElement>(null)
  // Issue #344: 记住上一次点击的 row key，用于 shift+click 区间多选。
  const lastClickedKeyRef = useRef<string | null>(null)

  useEffect(() => {
    if (!batchMode || !selectedItems.size) lastClickedKeyRef.current = null
  }, [batchMode, selectedItems.size])

  useEffect(() => { onCancelRestore?.() }, [onCancelRestore, search, type, sortField, sortOrder, page, pageSize])

  const restoreLastExport = async () => {
    if (await onRestoreLastExport?.()) {
      lastClickedKeyRef.current = null
      setSearch('')
      setType('all')
    }
  }

  const handleToggleSort = useCallback(() => {
    setSortOrder(sortOrder === 'asc' ? 'desc' : 'asc')
  }, [sortOrder, setSortOrder])

  /**
   * Issue #344: 处理批量模式下的行点击。
   * - 普通点击：和原本一样，反转单项选中状态。
   * - shift + 点击：把上次点击与本次点击之间所有项一起切换到「本次点击命中后的状态」，
   *   行为对齐 Windows 资源管理器；首次点击或上次点击的项不在当前可见列表里时退回普通点击。
   */
  const handleRowClick = useCallback(
    (e: React.MouseEvent, item: SessionItem) => {
      if (!batchMode) return
      const key = `${item.type}_${item.id}`
      if (e.shiftKey && lastClickedKeyRef.current && lastClickedKeyRef.current !== key) {
        const visible = paginatedItems
        const lastIdx = visible.findIndex(
          (it) => `${it.type}_${it.id}` === lastClickedKeyRef.current
        )
        const curIdx = visible.findIndex((it) => `${it.type}_${it.id}` === key)
        if (lastIdx >= 0 && curIdx >= 0) {
          const [lo, hi] = lastIdx < curIdx ? [lastIdx, curIdx] : [curIdx, lastIdx]
          const rangeIds = new Set<string>()
          for (let i = lo; i <= hi; i++) {
            const it = visible[i]
            rangeIds.add(`${it.type}_${it.id}`)
          }
          // 以本次点击的目标命中状态决定整段是加选还是反选：当前未选中 -> 全部加进选区；
          // 当前已选中 -> 整段一起退出选区。
          const targetMode: 'add' | 'remove' = selectedItems.has(key) ? 'remove' : 'add'
          if (onSelectMany) {
            onSelectMany(rangeIds, targetMode)
          } else {
            // 调用方没实现批量接口时退化成逐项 toggle，至少保留功能。
            rangeIds.forEach((rid) => {
              const [t, ...rest] = rid.split('_')
              const id = rest.join('_')
              const isSelected = selectedItems.has(rid)
              if (
                (targetMode === 'add' && !isSelected) ||
                (targetMode === 'remove' && isSelected)
              ) {
                onToggleItem?.(t as 'group' | 'friend', id)
              }
            })
          }
          lastClickedKeyRef.current = key
          return
        }
      }
      onToggleItem?.(item.type, item.id)
      lastClickedKeyRef.current = key
    },
    [batchMode, paginatedItems, selectedItems, onSelectMany, onToggleItem]
  )

  // Keyboard shortcuts
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || (e.target instanceof Element && e.target.closest('[role="dialog"], dialog'))) return
      // Don't trigger if user is typing in an input
      const isInputFocused = document.activeElement?.tagName === 'INPUT' ||
                             document.activeElement?.tagName === 'TEXTAREA'

      // Focus search with /
      if (e.key === '/' && !isInputFocused) {
        e.preventDefault()
        searchInputRef.current?.focus()
        return
      }

      // Clear search or exit batch mode with Escape
      if (e.key === 'Escape') {
        if (search) {
          setSearch('')
        } else if (batchMode) {
          onToggleBatchMode?.()
        }
        searchInputRef.current?.blur()
        return
      }

      // Navigate pages with arrow keys (when not in input)
      if (!isInputFocused) {
        if (e.key === 'ArrowLeft' && hasPrevPage) {
          e.preventDefault()
          setPage(page - 1)
        } else if (e.key === 'ArrowRight' && hasNextPage) {
          e.preventDefault()
          setPage(page + 1)
        }
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [search, setSearch, batchMode, onToggleBatchMode, page, setPage, hasPrevPage, hasNextPage])

  const renderSessionItem = useCallback((item: SessionItem, index: number, items: SessionItem[]) => {
    const isSelected = selectedItems.has(`${item.type}_${item.id}`)
    const isPreviousSelected =
      index > 0 && selectedItems.has(`${items[index - 1].type}_${items[index - 1].id}`)
    const isNextSelected =
      index < items.length - 1 && selectedItems.has(`${items[index + 1].type}_${items[index + 1].id}`)
    const isGroup = item.type === 'group'
    const group = isGroup ? (item.raw as Group) : null
    const friend = !isGroup ? (item.raw as Friend) : null

    return (
      <div
        key={`${item.type}_${item.id}`}
        className={[
          "group flex items-center px-3 py-3 transition-colors text-sm",
          batchMode
            ? isSelected
              ? "bg-black/[0.045] dark:bg-white/[0.075] cursor-pointer"
              : "hover:bg-black/[0.03] dark:hover:bg-white/[0.03] cursor-pointer"
            : "hover:bg-black/[0.03] dark:hover:bg-white/[0.03] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/30",
          isSelected && batchMode
            ? `${isPreviousSelected ? "rounded-t-none" : "rounded-t-xl"} ${isNextSelected ? "rounded-b-none" : "rounded-b-xl"}`
            : "rounded-xl",
        ].join(" ")}
        role={batchMode ? undefined : 'button'}
        tabIndex={batchMode ? undefined : 0}
        aria-label={batchMode ? undefined : `预览会话 ${item.name}`}
        onClick={e => {
          if (batchMode) handleRowClick(e, item)
          else onPreviewChat?.(item.id, e)
        }}
        onKeyDown={e => {
          if (!batchMode && e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) {
            e.preventDefault()
            onPreviewChat?.(item.id, e)
          }
        }}
      >
        <BatchSelectionCheckbox
          visible={batchMode}
          className="[--batch-selection-gap:0.75rem]"
          checked={isSelected}
          label={`选择会话 ${item.name}`}
        />

        <Avatar className="w-10 h-10 rounded-full overflow-hidden flex-shrink-0 mr-3">
          <AvatarImage src={item.avatarUrl} alt={item.name} />
          <AvatarFallback className="rounded-full text-xs">
            {item.name.charAt(0).toUpperCase()}
          </AvatarFallback>
        </Avatar>

        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <p className="text-sm font-medium text-foreground truncate">{item.name}</p>
          </div>
          <div className="flex items-center gap-2 text-xs text-muted-foreground/50">
            {renderMetaParts(item, group, friend)}
          </div>
        </div>

        {!batchMode && (
          <div className="ml-3 flex items-center gap-1.5 flex-shrink-0">
            <button
              className="inline-flex items-center justify-center h-7 px-3 text-[12px] font-medium text-muted-foreground bg-transparent hover:text-foreground rounded-full transition-colors opacity-0 group-hover:opacity-100"
              onClick={e => {
                e.stopPropagation()
                onPreviewChat?.(item.id, e)
              }}
            >
              预览
            </button>
            <button
              type="button"
              className="theme-control inline-flex items-center justify-center h-7 px-3 text-[12px] font-medium text-neutral-700 bg-white border border-black/5 shadow-[0_1px_2px_rgba(0,0,0,0.04)] hover:border-black/10 hover:bg-neutral-50 hover:text-neutral-900 rounded-full transition-colors"
              onClick={e => {
                e.stopPropagation()
                onExportChat?.(item.id, e)
              }}
            >
              导出
            </button>
          </div>
        )}
      </div>
    )
  }, [batchMode, selectedItems, onToggleItem, onPreviewChat, onExportChat, handleRowClick])

  return (
    <div className="space-y-0">
      {/* Search and Filter Bar */}
      <div className="flex flex-col sm:flex-row items-center gap-1.5">
        {/* Search Input */}
        <div className="relative w-full flex-1">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground/60 pointer-events-none" />
          <Input
            ref={searchInputRef}
            placeholder="搜索会话名称、备注或 ID..."
            value={search}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setSearch(e.target.value)}
            className="theme-control h-8 pl-9 pr-8 text-[13px] rounded-full bg-white border border-black/[0.03] shadow-[0_1px_2px_rgba(0,0,0,0.02)] hover:border-black/[0.08] focus-visible:ring-0 focus-visible:border-black/[0.12]"
          />
          {search && (
            <button
              onClick={() => setSearch("")}
              className="absolute right-2 top-1/2 -translate-y-1/2 p-0.5 rounded-full hover:bg-muted text-muted-foreground hover:text-foreground transition-colors"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </div>

        {/* Filter Controls */}
        <div className="flex items-center gap-2">
          {/* Type Filter */}
          <PillDropdown
            frosted
            value={type}
            onChange={(v) => setType(v as SessionType)}
            options={[
              { value: "all", label: `全部 (${groupCount + friendCount + officialCount + otherCount})` },
              { value: "group", label: `群组 (${groupCount})` },
              { value: "friend", label: `好友 (${friendCount})` },
              { value: "official", label: `公众号 / 服务号 (${officialCount})` },
              { value: "other", label: `其他会话 (${otherCount})` },
            ]}
          />

          {/* Sort Field */}
          <PillDropdown
            frosted
            value={sortField}
            onChange={(v) => setSortField(v as SortField)}
            leadingAction={{
              label: "上一次导出",
              disabled: !canRestoreLastExport,
              onSelect: () => void restoreLastExport(),
            }}
            options={[
              { value: "frequentExport", label: "常用导出" },
              { value: "name", label: "名称" },
              { value: "memberCount", label: "人数" },
              { value: "id", label: "ID" },
              // Issue #344: 按最近一条消息时间 / 已导出消息数排序。
              { value: "lastActivity", label: "最近活跃" },
              { value: "exportedCount", label: "已导出条数" },
            ]}
          />

          {/* Sort Order Toggle */}
          <button
            type="button"
            aria-label="切换排序方向"
            className="theme-control flex-shrink-0 h-8 w-8 rounded-full bg-white border border-black/[0.03] shadow-[0_1px_2px_rgba(0,0,0,0.02)] flex items-center justify-center text-neutral-600 hover:border-black/[0.08] hover:bg-neutral-50 hover:text-neutral-900 transition-colors"
            onClick={handleToggleSort}
          >
            {sortOrder === 'asc' ? (
              <ArrowUpNarrowWide className="w-4 h-4" />
            ) : (
              <ArrowDownWideNarrow className="w-4 h-4" />
            )}
          </button>

        </div>
      </div>

      {/* Session List */}
      {totalItems === 0 ? (
        <div className="py-16 mt-4 text-center">
          {groups.length === 0 && friends.length === 0 ? (
            <>
              <p className="text-sm text-foreground">{hasHiddenSessions ? '暂无可见会话' : '暂无会话数据'}</p>
              <p className="text-xs text-muted-foreground mt-1">
                {hasHiddenSessions ? '可在「设置 → 数据来源 → 隐藏列表」中恢复会话。' : '请确认微信归档已连接，然后刷新列表。'}
              </p>
            </>
          ) : (
            <>
              <Filter className="w-10 h-10 text-muted-foreground/20 mx-auto mb-3" />
              <p className="text-sm text-foreground">没有符合条件的会话</p>
              <p className="text-xs text-muted-foreground/60 mt-1">
                尝试调整搜索条件或
                <button
                  onClick={resetFilters}
                  className="text-primary hover:underline ml-1"
                >
                  清除筛选
                </button>
              </p>
            </>
          )}
        </div>
      ) : (
        <div className="flex flex-col mt-4">
          {paginatedItems.map(renderSessionItem)}
        </div>
      )}

      {/* Floating Batch Toolbar */}
      <div className="contents" inert={!batchMode}>
      <AnimatePresence>
        {batchMode && (
          <motion.div
            initial={{ opacity: 0, scale: 0.94 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.94 }}
            transition={{ type: "spring", stiffness: 400, damping: 35, mass: 0.8 }}
            data-testid="batch-selection-toolbar"
            className={[
              "batch-selection-surface frosted-surface sticky z-50 mx-auto mt-3 flex w-max max-w-full flex-wrap items-center justify-center gap-1 rounded-[24px] px-2 py-1.5",
              totalPages > 1 ? "bottom-16 mb-2" : "bottom-8",
            ].join(" ")}
          >
              <span className="text-[13px] font-medium text-foreground px-3 tabular-nums">
                已选择 {selectedItems.size} 项
              </span>
              {selectedItems.size > 0 && (
                <>
                  <button onClick={onClearSelection} className={selectionAction}>清空</button>
                  <button onClick={onHideSelected} disabled={!onHideSelected} className={selectionAction}>隐藏</button>
                </>
              )}
              <span className="w-px h-4 bg-black/[0.08] dark:bg-white/[0.1]" />
              {type === 'all' && (
                <>
                  <button
                    onClick={() => {
                      const ids = new Set<string>()
                      filteredItems.forEach((item) => {
                        if (item.type === 'group') ids.add(`group_${item.id}`)
                      })
                      onSelectMany ? onSelectMany(ids, 'add') : onSelectAll?.(ids)
                    }}
                    className="px-3 py-1.5 text-[13px] text-muted-foreground hover:text-foreground rounded-full hover:bg-black/[0.04] dark:hover:bg-white/[0.06] transition-colors"
                  >
                    全选群
                  </button>
                  <button
                    onClick={() => {
                      const ids = new Set<string>()
                      filteredItems.forEach((item) => {
                        if ((item.category || item.type) === 'friend') ids.add(`friend_${item.id}`)
                      })
                      onSelectMany ? onSelectMany(ids, 'add') : onSelectAll?.(ids)
                    }}
                    className="px-3 py-1.5 text-[13px] text-muted-foreground hover:text-foreground rounded-full hover:bg-black/[0.04] dark:hover:bg-white/[0.06] transition-colors"
                  >
                    全选好友
                  </button>
                </>
              )}
              <button
                onClick={() => {
                  const ids = new Set<string>()
                  filteredItems.forEach(item => {
                    ids.add(item.type === 'group' ? `group_${item.id}` : `friend_${item.id}`)
                  })
                  onSelectAll?.(ids)
                }}
                className="px-3 py-1.5 text-[13px] text-muted-foreground hover:text-foreground rounded-full hover:bg-black/[0.04] dark:hover:bg-white/[0.06] transition-colors"
              >
                全选当前
              </button>
              <span className="w-px h-4 bg-black/[0.08] dark:bg-white/[0.1]" />
              <button
                onClick={onOpenBatchExportDialog}
                disabled={selectedItems.size === 0}
                className="px-4 py-1.5 text-[13px] font-medium text-primary-foreground bg-primary rounded-full hover:bg-primary/90 transition-colors disabled:opacity-40 disabled:pointer-events-none"
              >
                设置并导出
              </button>
              <button
                onClick={onToggleBatchMode}
                aria-label="取消批量选择"
                className="p-1.5 text-muted-foreground hover:text-foreground rounded-full hover:bg-black/[0.04] dark:hover:bg-white/[0.06] transition-colors ml-1"
              >
                <X className="w-3.5 h-3.5" />
              </button>
          </motion.div>
        )}
      </AnimatePresence>
      </div>

      {/* Pagination */}
      {totalPages > 1 && (
        <div data-testid="session-pagination" className="flex flex-wrap items-center justify-between gap-2 pt-3">
          <div className="flex items-center gap-1.5">
            <span className="text-sm text-muted-foreground/60">每页</span>
            <PillDropdown
              value={pageSize.toString()}
              onChange={(v) => setPageSize(Number(v))}
              options={PAGE_SIZE_OPTIONS.map((size) => ({
                value: size.toString(),
                label: size.toString(),
              }))}
            />
            <span className="text-sm text-muted-foreground/60">条</span>
          </div>

          <div className="flex items-center gap-0.5">
            <Button
              aria-label="第一页"
              variant="ghost"
              size="icon"
              className="h-8 w-8 rounded-full"
              disabled={page === 1}
              onClick={() => setPage(1)}
            >
              <ChevronsLeft className="w-3.5 h-3.5" />
            </Button>
            <Button
              aria-label="上一页"
              variant="ghost"
              size="icon"
              className="h-8 w-8 rounded-full"
              disabled={!hasPrevPage}
              onClick={() => setPage(page - 1)}
            >
              <ChevronLeft className="w-3.5 h-3.5" />
            </Button>

            <div className="flex items-center gap-1 px-2">
              <span className="text-sm font-medium">{page}</span>
              <span className="text-sm text-muted-foreground/50">/</span>
              <span className="text-sm text-muted-foreground/50">{totalPages}</span>
            </div>

            <Button
              aria-label="下一页"
              variant="ghost"
              size="icon"
              className="h-8 w-8 rounded-full"
              disabled={!hasNextPage}
              onClick={() => setPage(page + 1)}
            >
              <ChevronRight className="w-3.5 h-3.5" />
            </Button>
            <Button
              aria-label="最后一页"
              variant="ghost"
              size="icon"
              className="h-8 w-8 rounded-full"
              disabled={page === totalPages}
              onClick={() => setPage(totalPages)}
            >
              <ChevronsRight className="w-3.5 h-3.5" />
            </Button>
          </div>

          <div className="text-sm text-muted-foreground/50">
            {(page - 1) * pageSize + 1} - {Math.min(page * pageSize, totalItems)} / {totalItems}
          </div>
        </div>
      )}
    </div>
  )
}

export const SessionList = memo(SessionListComponent)
SessionList.displayName = "SessionList"
