/**
 * Upstream Component: TransitionPanel
 * Source: Motion Primitives (https://motion-primitives.com/docs/transition-panel)
 * Repository: https://github.com/ibelick/motion-primitives/blob/main/components/core/transition-panel.tsx
 * Version: main (2026)
 * License: MIT License — Copyright (c) 2024 ibelick
 * Modifications: Added reduced-motion fallback so users disabling animations get instant panel switches.
 */
import { AnimatePresence, Transition, Variant, motion, MotionProps, useReducedMotion } from 'motion/react'
import { cn } from '@/lib/utils'
import React from 'react'

export type TransitionPanelProps = {
  children: React.ReactNode[]
  className?: string
  transition?: Transition
  activeIndex: number
  reduceMotionOverride?: boolean
  variants?: { enter: Variant; center: Variant; exit: Variant }
} & MotionProps

export function TransitionPanel({
  children,
  className,
  transition = { duration: 0.22, ease: 'easeOut' },
  variants = {
    enter: { opacity: 0, y: 8 },
    center: { opacity: 1, y: 0 },
    exit: { opacity: 0, y: -8 },
  },
  activeIndex,
  reduceMotionOverride = false,
  ...motionProps
}: TransitionPanelProps) {
  const sysReduced = useReducedMotion()
  if (sysReduced || reduceMotionOverride) {
    return <div className={cn('relative', className)}>{children[activeIndex]}</div>
  }

  return (
    <div className={cn('relative', className)}>
      <AnimatePresence initial={false} mode="wait" custom={motionProps.custom}>
        <motion.div
          key={activeIndex}
          variants={variants}
          transition={transition}
          initial="enter"
          animate="center"
          exit="exit"
          {...motionProps}
        >
          {children[activeIndex]}
        </motion.div>
      </AnimatePresence>
    </div>
  )
}
