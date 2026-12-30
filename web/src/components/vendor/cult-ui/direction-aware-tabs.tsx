/**
 * Upstream Component: DirectionAwareTabs & HaloProgressBar
 * Source: Cult UI (https://www.cult-ui.com/docs/components/direction-aware-tabs & halo-progress)
 * Repository: https://github.com/nolly-studio/cult-ui
 * Version: main (2026)
 * License: MIT License — Copyright (c) 2023 Jordan-Gilliam
 * Modifications:
 *  - Restyled as Apple macOS native Segmented Control (light neutral pill tray + crisp white active thumb);
 *  - Adapted HaloProgress to clean Apple Storage bar aesthetic with crisp single-hue tones and smooth spring scaleX.
 */
import { ReactNode, useMemo, useState } from 'react'
import { AnimatePresence, motion, MotionConfig, useReducedMotion } from 'motion/react'
import useMeasure from 'react-use-measure'
import { cn } from '@/lib/utils'

export type CultTab = {
  id: number
  label: ReactNode
  content: ReactNode
}

interface DirectionAwareTabsProps {
  tabs: CultTab[]
  className?: string
  rounded?: string
  roundedInner?: string
  reduceMotionOverride?: boolean
  onChange?: (newId: number) => void
}

export function DirectionAwareTabs({
  tabs,
  className,
  rounded = 'rounded-xl',
  roundedInner = 'rounded-[9px]',
  reduceMotionOverride = false,
  onChange,
}: DirectionAwareTabsProps) {
  const [activeTab, setActiveTab] = useState(0)
  const [direction, setDirection] = useState(0)
  const [ref, bounds] = useMeasure()
  const sysReduced = useReducedMotion()
  const reduce = Boolean(sysReduced || reduceMotionOverride)

  const content = useMemo(() => {
    const activeTabContent = tabs.find((tab) => tab.id === activeTab)?.content
    return activeTabContent || null
  }, [activeTab, tabs])

  const handleTabClick = (newTabId: number) => {
    if (newTabId !== activeTab) {
      const newDirection = newTabId > activeTab ? 1 : -1
      setDirection(newDirection)
      setActiveTab(newTabId)
      onChange?.(newTabId)
    }
  }

  const variants = {
    initial: (dir: number) => ({
      x: reduce ? 0 : 28 * dir,
      opacity: 0,
    }),
    active: {
      x: 0,
      opacity: 1,
    },
    exit: (dir: number) => ({
      x: reduce ? 0 : -28 * dir,
      opacity: 0,
    }),
  }

  return (
    <div className="flex w-full flex-col">
      <div
        role="tablist"
        className={cn(
          'inline-flex flex-wrap items-center gap-1 self-start bg-[var(--surface-subtle)] p-1',
          rounded,
          className
        )}
      >
        {tabs.map((tab) => (
          <button
            key={tab.id}
            role="tab"
            type="button"
            aria-selected={activeTab === tab.id}
            tabIndex={activeTab===tab.id?0:-1}
            onKeyDown={e=>{
              if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return
              e.preventDefault()
              const index=tabs.findIndex(t=>t.id===tab.id)
              const next=e.key==='Home'?0:e.key==='End'?tabs.length-1:(index+(e.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length
              handleTabClick(tabs[next].id)
              ;(e.currentTarget.parentElement?.querySelectorAll('[role="tab"]')[next] as HTMLElement)?.focus()
            }}
            onClick={() => handleTabClick(tab.id)}
            className={cn(
              'relative flex items-center gap-1.5 px-3.5 py-1.5 text-[13px] font-medium transition-colors focus-visible:ring-2 focus-visible:ring-[#0071e3] focus-visible:outline-none',
              activeTab === tab.id ? 'text-[var(--ink-primary)]' : 'text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]',
              roundedInner
            )}
          >
            {activeTab === tab.id && (
              <motion.span
                layoutId="cult-macos-segmented-thumb"
                className={cn(
                  'absolute inset-0 z-0 bg-[var(--surface-solid)] shadow-[0_1px_3px_rgba(15,28,46,0.10),0_0_0_1px_rgba(15,28,46,0.04)]',
                  roundedInner
                )}
                transition={reduce ? { duration: 0 } : { type: 'spring', bounce: 0.12, duration: 0.3 }}
              />
            )}
            <span className="relative z-10 flex items-center gap-1.5">{tab.label}</span>
          </button>
        ))}
      </div>

      <MotionConfig transition={reduce ? { duration: 0.01 } : { duration: 0.22, ease: [0.22, 1, 0.36, 1] }}>
        <motion.div
          className="relative mt-4 w-full overflow-hidden"
          initial={false}
          animate={bounds.height > 0 ? { height: bounds.height } : undefined}
        >
          <div ref={ref} className="w-full">
            <AnimatePresence custom={direction} mode="wait">
              <motion.div
                key={activeTab}
                variants={variants}
                initial="initial"
                animate="active"
                exit="exit"
                custom={direction}
              >
                {content}
              </motion.div>
            </AnimatePresence>
          </div>
        </motion.div>
      </MotionConfig>
    </div>
  )
}

const layoutSpring = {
  type: 'spring' as const,
  bounce: 0.06,
  damping: 34,
  stiffness: 380,
}

export function HaloProgress({
  value,
  max = 100,
  label,
  rightText,
  tone = 'blue',
  className,
}: {
  value: number | null
  max?: number
  label?: ReactNode
  rightText?: ReactNode
  tone?: 'blue' | 'cyan' | 'amber' | 'rose' | 'emerald'
  className?: string
}) {
  const reduceMotion = useReducedMotion() ?? false
  const isIndeterminate = value === null
  const pct = value === null || max <= 0 ? 0 : Math.min(1, Math.max(0, value / max))

  const barColors = {
    blue: 'bg-[#0071e3]',
    cyan: 'bg-[#0071e3]',
    amber: 'bg-[#f59e0b]',
    rose: 'bg-[#ff3b30]',
    emerald: 'bg-[#34c759]',
  }[tone]

  return (
    <div className={cn('flex w-full flex-col gap-1.5', className)}>
      {(label != null || rightText != null) && (
        <div className="flex items-baseline justify-between gap-2 text-[12px]">
          <span className="font-medium text-[var(--ink-primary)]">{label}</span>
          <span className="tabular-nums text-[var(--ink-muted)]">{rightText}</span>
        </div>
      )}
      <div
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={value === null ? undefined : Math.round(value)}
        className="relative h-2 w-full overflow-hidden rounded-full bg-[var(--track)]"
      >
        {isIndeterminate ? (
          <motion.div
            animate={reduceMotion ? { x: '0%' } : { x: ['-45%', '145%'] }}
            className={cn('absolute inset-y-0 left-0 h-full w-2/5 rounded-full', barColors)}
            transition={{
              duration: reduceMotion ? 0.01 : 1.15,
              ease: 'easeInOut',
              repeat: reduceMotion ? 0 : Number.POSITIVE_INFINITY,
            }}
          />
        ) : (
          <motion.div
            animate={{ scaleX: pct }}
            initial={false}
            className={cn('absolute inset-y-0 left-0 h-full w-full origin-left rounded-full', barColors)}
            transition={reduceMotion ? { duration: 0 } : layoutSpring}
          />
        )}
      </div>
    </div>
  )
}
