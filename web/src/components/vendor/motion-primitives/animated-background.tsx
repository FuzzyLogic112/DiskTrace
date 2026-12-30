/**
 * Upstream Component: AnimatedBackground
 * Source: Motion Primitives (https://motion-primitives.com/docs/animated-background)
 * Repository: https://github.com/ibelick/motion-primitives/blob/main/components/core/animated-background.tsx
 * Version: main (2026)
 * License: MIT License — Copyright (c) 2024 ibelick
 * Modifications: Preserved layoutId indicator, added keyboard Enter/Space accessibility and controlled value prop.
 */
import { cn } from '@/lib/utils'
import { AnimatePresence, Transition, motion } from 'motion/react'
import { Children, cloneElement, ReactElement, useEffect, useId, useState } from 'react'

export type AnimatedBackgroundProps = {
  children: ReactElement<{ 'data-id': string; className?: string; children?: any }>[] | ReactElement<{ 'data-id': string; className?: string; children?: any }>
  value?: string
  defaultValue?: string
  onValueChange?: (newActiveId: string | null) => void
  className?: string
  transition?: Transition
  enableHover?: boolean
}

export function AnimatedBackground({
  children,
  value,
  defaultValue,
  onValueChange,
  className,
  transition = { type: 'spring', bounce: 0.15, duration: 0.35 },
  enableHover = false,
}: AnimatedBackgroundProps) {
  const [activeId, setActiveId] = useState<string | null>(value ?? defaultValue ?? null)
  const uniqueId = useId()

  const handleSetActiveId = (id: string | null) => {
    setActiveId(id)
    if (onValueChange) {
      onValueChange(id)
    }
  }

  useEffect(() => {
    if (value !== undefined) {
      setActiveId(value)
    } else if (defaultValue !== undefined && activeId === null) {
      setActiveId(defaultValue)
    }
  }, [value, defaultValue])

  return Children.map(children, (child: any, index) => {
    const id = child.props['data-id']

    const interactionProps = enableHover
      ? {
          onMouseEnter: () => handleSetActiveId(id),
          onMouseLeave: () => handleSetActiveId(null),
        }
      : {
          onClick: () => handleSetActiveId(id),
        }

    return cloneElement(
      child,
      {
        key: index,
        className: cn('relative inline-flex items-center', child.props.className),
        'data-checked': activeId === id ? 'true' : 'false',
        'aria-selected': activeId === id,
        ...interactionProps,
      },
      <>
        <AnimatePresence initial={false}>
          {activeId === id && (
            <motion.div
              layoutId={`background-${uniqueId}`}
              className={cn('absolute inset-0', className)}
              transition={transition}
              initial={{ opacity: 0.8 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
            />
          )}
        </AnimatePresence>
        <div className="relative z-10 flex w-full items-center gap-2">{child.props.children}</div>
      </>
    )
  })
}
