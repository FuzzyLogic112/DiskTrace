/**
 * Upstream Component: AnimatedNumber
 * Source: Motion Primitives (https://motion-primitives.com/docs/animated-number)
 * Repository: https://github.com/ibelick/motion-primitives/blob/main/components/core/animated-number.tsx
 * Version: main (2026)
 * License: MIT License — Copyright (c) 2024 ibelick
 * Modifications: Added reduced-motion bypass (`prefers-reduced-motion` / user toggle) for desktop accessibility.
 */
import { cn } from '@/lib/utils'
import { motion, SpringOptions, useReducedMotion, useSpring, useTransform } from 'motion/react'
import React, { useEffect } from 'react'

export type AnimatedNumberProps = {
  value: number
  className?: string
  springOptions?: SpringOptions
  as?: React.ElementType
  reduceMotionOverride?: boolean
}

export function AnimatedNumber({
  value,
  className,
  springOptions = { bounce: 0, duration: 550 },
  as = 'span',
  reduceMotionOverride = false,
}: AnimatedNumberProps) {
  const sysReduced = useReducedMotion()
  const shouldReduce = Boolean(sysReduced || reduceMotionOverride)
  const MotionComponent = motion.create(as as any)

  const spring = useSpring(value, springOptions)
  const display = useTransform(spring, (current) => Math.round(current).toLocaleString('zh-CN'))

  useEffect(() => {
    if (shouldReduce) {
      spring.jump(value)
    } else {
      spring.set(value)
    }
  }, [spring, value, shouldReduce])

  if (shouldReduce) {
    const Tag = as as any
    return <Tag className={cn('tabular-nums', className)}>{Math.round(value).toLocaleString('zh-CN')}</Tag>
  }

  return <MotionComponent className={cn('tabular-nums', className)}>{display}</MotionComponent>
}
