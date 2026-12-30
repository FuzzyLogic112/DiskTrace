/**
 * Upstream Component: SpotlightCard
 * Source: React Bits (https://reactbits.dev/components/spotlight-card)
 * Repository: https://github.com/DavidHDev/react-bits/blob/main/src/ts-tailwind/Components/SpotlightCard/SpotlightCard.tsx
 * Version: main (2026)
 * License: MIT + Commons Clause License Condition v1.0 — Copyright (c) 2026 David Haz
 *   (Permitted for free integration and distribution as part of an application/product; not redistributed as a standalone UI kit)
 * Modifications: Restyled to Apple light frosted-glass surface with ultra-subtle specular cursor light and hairline borders.
 */
import React, { useEffect, useRef } from 'react'
import { cn } from '@/lib/utils'

export type SpotlightCardProps = React.HTMLAttributes<HTMLDivElement> & {
  spotlightColor?: string
  intensity?: number
  spotlightSize?: number
}

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value))

export function SpotlightCard({
  children,
  className = '',
  style,
  spotlightColor = '#0071e3',
  intensity = 0.055,
  spotlightSize = 260,
  ...rest
}: SpotlightCardProps) {
  const divRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const el = divRef.current
    if (!el) return
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
    if (reduce) return

    const handleMove = (e: PointerEvent) => {
      const rect = el.getBoundingClientRect()
      el.style.setProperty('--spot-x', `${e.clientX - rect.left}px`)
      el.style.setProperty('--spot-y', `${e.clientY - rect.top}px`)
    }
    el.addEventListener('pointermove', handleMove)
    return () => el.removeEventListener('pointermove', handleMove)
  }, [])

  const safeIntensity = clamp(intensity, 0, 0.14)

  return (
    <div
      ref={divRef}
      className={cn(
        'apple-card group relative isolate overflow-hidden rounded-[16px] p-5 transition-[border-color,box-shadow] duration-200 hover:border-[#c9d6e4]',
        className
      )}
      style={
        {
          '--spot-color': spotlightColor,
          '--spot-size': `${spotlightSize}px`,
          ...style,
        } as React.CSSProperties
      }
      {...rest}
    >
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 -z-10 opacity-0 transition-opacity duration-300 group-hover:opacity-100"
        style={{
          background: `radial-gradient(circle var(--spot-size) at var(--spot-x, 50%) var(--spot-y, 50%), color-mix(in srgb, var(--spot-color) ${Math.round(safeIntensity * 100)}%, transparent), transparent 76%)`,
        }}
      />
      {children}
    </div>
  )
}
