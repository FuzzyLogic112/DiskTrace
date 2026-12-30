import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { BorderBeam } from 'border-beam'
import {
  AlertTriangle,
  Archive,
  BatteryCharging,
  CalendarClock,
  CheckCircle2,
  ChevronRight,
  Copy,
  Database,
  Eye,
  FileSearch,
  FolderPlus,
  Gamepad2,
  HardDrive,
  History,
  Lock,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
  Unlock,
  Usb,
  XCircle,
} from 'lucide-react'

import { AnimatedNumber } from '@/components/vendor/motion-primitives/animated-number'
import { AnimatedBackground } from '@/components/vendor/motion-primitives/animated-background'
import { TransitionPanel } from '@/components/vendor/motion-primitives/transition-panel'
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from '@/components/vendor/motion-primitives/accordion'
import { DirectionAwareTabs, HaloProgress } from '@/components/vendor/cult-ui/direction-aware-tabs'
import { SpotlightCard } from '@/components/vendor/react-bits/spotlight-card'
import { apiDelete, apiGet, apiPost } from '@/lib/api'
import { cn, formatBytes, formatTime } from '@/lib/utils'

const NAV_ITEMS = [
  { id: 'overview', idx: 0, label: '储存空间总览', icon: HardDrive, shortcut: 'Alt+1' },
  { id: 'detail', idx: 1, label: '磁盘详情与增量', icon: FileSearch, shortcut: 'Alt+2' },
  { id: 'duplicates', idx: 2, label: '跨盘精确查重', icon: Copy, shortcut: 'Alt+3' },
  { id: 'cleanup', idx: 3, label: '清理建议与授权', icon: ShieldCheck, shortcut: 'Alt+4' },
  { id: 'schedules', idx: 4, label: '日周月计划日志', icon: CalendarClock, shortcut: 'Alt+5' },
  { id: 'backups', idx: 5, label: '备份中心与恢复', icon: Archive, shortcut: 'Alt+6' },
]

// macOS 系统设置 · 储存空间同款高辨识度分色（清晰干净、零霓虹荧光）
const STORAGE_BAR_COLORS = [
  '#0071e3', // Apple Blue
  '#34c759', // Apple Green
  '#ff9500', // Apple Orange
  '#af52de', // Apple Purple
  '#ff3b30', // Apple Red
  '#5ac8fa', // Sky
  '#8e8e93', // Neutral Gray
]

export default function App() {
  const [navIdx, setNavIdx] = useState(0)
  const [reduceMotion, setReduceMotion] = useState(false)
  const [uiScale, setUiScale] = useState<'100' | '110'>('100')

  const [overview, setOverview] = useState<any>(null)
  const [selectedVolId, setSelectedVolId] = useState<string>('')
  const [volDetail, setVolDetail] = useState<any>(null)
  const [protection, setProtection] = useState<any>(null)
  const [backupsData, setBackupsData] = useState<any>(null)
  const [schedules, setSchedules] = useState<any[]>([])
  const [dupResult, setDupResult] = useState<any>(null)

  const [activeScanTask, setActiveScanTask] = useState<any>(null)
  const [banner, setBanner] = useState<{ tone: 'ok' | 'warn' | 'err'; text: string } | null>(null)
  const [loading, setLoading] = useState(false)
  const [showDrillDrawer, setShowDrillDrawer] = useState(false)

  // 危险动作双重确认对话框（作用范围与后果始终清晰可见）
  const [dangerModal, setDangerModal] = useState<{
    kind: 'rule_cleanup' | 'manual_cleanup' | 'restore'
    title: string
    scopeSummary: string
    consequenceSummary: string
    payload: any
  } | null>(null)

  // 表单与筛选状态
  const [customDirInput, setCustomDirInput] = useState('')
  const [minSizeFilterKB, setMinSizeFilterKB] = useState<string>('0')
  const [ownerFilter, setOwnerFilter] = useState<string>('')
  const [selectedManualFiles, setSelectedManualFiles] = useState<string[]>([])
  const [dupVolIds, setDupVolIds] = useState<string[]>([])
  const [selectedDupFiles, setSelectedDupFiles] = useState<{ volume_id: string; abs_path: string }[]>([])

  // 备份与加密参数
  const [archiveFormat, setArchiveFormat] = useState<'zip' | '7z'>('zip')
  const [compressionLevel, setCompressionLevel] = useState<number>(5)
  const [archivePassword, setArchivePassword] = useState<string>('')
  const [retentionDays, setRetentionDays] = useState<number>(30)
  const [importantLockNew, setImportantLockNew] = useState<boolean>(false)

  // 备份中心浏览与恢复
  const [browsingBackup, setBrowsingBackup] = useState<any>(null)
  const [selectedRestoreArcs, setSelectedRestoreArcs] = useState<string[]>([])
  const [restoreTargetDir, setRestoreTargetDir] = useState<string>('')
  const [restoreConflict, setRestoreConflict] = useState<'skip' | 'rename' | 'overwrite'>('skip')
  const [restorePassword, setRestorePassword] = useState<string>('')

  // 保护名单输入
  const [newProtectedPattern, setNewProtectedPattern] = useState('')
  const [newProtectedReason, setNewProtectedReason] = useState('用户手动保护目录')

  // 计划调度表单
  const [schedKind, setSchedKind] = useState<'cleanup' | 'backup'>('cleanup')
  const [schedCadence, setSchedCadence] = useState<'daily' | 'weekly' | 'monthly'>('weekly')
  const [schedTime, setSchedTime] = useState('03:00')
  const [schedMinKB, setSchedMinKB] = useState(256)
  const [schedIdleSec, setSchedIdleSec] = useState(180)
  const [schedPauseBattery, setSchedPauseBattery] = useState(true)
  const [schedPauseGame, setSchedPauseGame] = useState(true)
  const [schedMissedPolicy, setSchedMissedPolicy] = useState<'run_on_next_check' | 'skip_to_next' | 'notify_only'>('run_on_next_check')
  const [schedRuleIds, setSchedRuleIds] = useState<string[]>([])
  const [schedWeekday, setSchedWeekday] = useState(0)
  const [schedMonthday, setSchedMonthday] = useState(1)
  const [autoCheck, setAutoCheck] = useState(false)
  const [schedSources, setSchedSources] = useState('')
  useEffect(() => {
    setSchedRuleIds([])
    setSchedSources('')
  }, [selectedVolId])

  const notify = (tone: 'ok' | 'warn' | 'err', text: string) => {
    setBanner({ tone, text })
  }

  const refreshAll = useCallback(
    async (keepVolId?: string) => {
      try {
        const [ov, prot, bkps, schedRes] = await Promise.all([
          apiGet('/api/overview'),
          apiGet('/api/protection'),
          apiGet('/api/backups'),
          apiGet('/api/schedules'),
        ])
        setOverview(ov)
        setProtection(prot)
        setBackupsData(bkps)
        setSchedules(schedRes.schedules || [])

        const vols: any[] = ov.volumes || []
        const targetVid =
          keepVolId ||
          selectedVolId ||
          vols.find((v) => v.is_virtual_test)?.volume_id ||
          vols[0]?.volume_id ||
          ''

        if (targetVid) {
          setSelectedVolId(targetVid)
          const minBytes = Number(minSizeFilterKB || 0) > 0 ? Number(minSizeFilterKB) * 1024 : undefined
          const qs = new URLSearchParams()
          if (minBytes) qs.set('min_size', String(minBytes))
          if (ownerFilter) qs.set('owner', ownerFilter)
          const det = await apiGet(`/api/volumes/${encodeURIComponent(targetVid)}/detail?${qs.toString()}`)
          setVolDetail(det)
        }

        if (dupVolIds.length === 0 && vols.length > 0) {
          setDupVolIds(vols.filter((v) => v.is_virtual_test).map((v) => v.volume_id))
        }
      } catch (err: any) {
        notify('err', err.message || '刷新本地引擎状态失败')
      }
    },
    [selectedVolId, minSizeFilterKB, ownerFilter, dupVolIds.length]
  )

  useEffect(() => {
    if (!autoCheck) return
    let cancelled = false
    let timer: number
    async function tick() {
      try {
        const result = await apiPost('/api/schedules/run-due-check')
        if (!cancelled && result.reports?.some((r: any) => r.action !== 'paused')) {
          const data = await apiGet('/api/schedules')
          if (!cancelled) setSchedules(data.schedules || [])
        }
      } catch (err: any) {
        if (!cancelled) {
          setAutoCheck(false)
          notify('err', err.message || '到期检查失败，自动检查已暂停')
          return
        }
      }
      if (!cancelled) timer = window.setTimeout(tick, 30000)
    }
    timer = window.setTimeout(tick, 500)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [autoCheck])

  useEffect(() => {
    refreshAll()
  }, [])

  useEffect(() => {
    if (!selectedVolId) return
    const minBytes = Number(minSizeFilterKB || 0) > 0 ? Number(minSizeFilterKB) * 1024 : undefined
    const qs = new URLSearchParams()
    if (minBytes) qs.set('min_size', String(minBytes))
    if (ownerFilter) qs.set('owner', ownerFilter)
    apiGet(`/api/volumes/${encodeURIComponent(selectedVolId)}/detail?${qs.toString()}`)
      .then((d) => setVolDetail(d))
      .catch((e) => notify('err', e.message))
  }, [selectedVolId, minSizeFilterKB, ownerFilter])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && dangerModal) {
        setDangerModal(null)
      }
      if (e.altKey && ['1', '2', '3', '4', '5', '6'].includes(e.key)) {
        e.preventDefault()
        setNavIdx(Number(e.key) - 1)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [dangerModal])

  useEffect(() => {
    if (!activeScanTask || activeScanTask.status !== 'running') return
    const timer = setInterval(async () => {
      try {
        const st = await apiGet(`/api/scan/status/${activeScanTask.task_id}`)
        setActiveScanTask(st)
        if (st.status !== 'running') {
          clearInterval(timer)
          notify(
            st.status === 'completed' ? 'ok' : 'warn',
            `只读扫描已结束 (${st.status})：共扫描 ${st.scanned_files} 个文件 (${formatBytes(st.scanned_bytes)})，跳过遗漏 ${st.skipped_count} 项。`
          )
          refreshAll(st.volume_id)
        }
      } catch {
        clearInterval(timer)
      }
    }, 350)
    return () => clearInterval(timer)
  }, [activeScanTask, refreshAll])

  const startScan = async (volumeId: string, note = '') => {
    try {
      const res = await apiPost('/api/scan/start', {
        volume_id: volumeId,
        async_mode: true,
        max_files_limit: 60000,
        note,
      })
      setActiveScanTask(res.task)
    } catch (err: any) {
      notify('err', err.message)
    }
  }

  const scanAllSandboxVolumes = async () => {
    if (!overview?.volumes) return
    setLoading(true)
    try {
      const sandboxVols = overview.volumes.filter((v: any) => v.is_virtual_test && v.is_supported)
      for (const v of sandboxVols) {
        await apiPost('/api/scan/start', {
          volume_id: v.volume_id,
          async_mode: false,
          note: '全隔离卷批量快照扫描',
        })
      }
      await refreshAll(selectedVolId)
      notify('ok', `已完成 ${sandboxVols.length} 块隔离测试卷的只读快照与归属分析。`)
    } catch (err: any) {
      notify('err', err.message)
    } finally {
      setLoading(false)
    }
  }

  const cancelRunningScan = async () => {
    if (!activeScanTask) return
    try {
      await apiPost(`/api/scan/cancel/${activeScanTask.task_id}`)
      notify('warn', '已发送取消指令，正在安全收尾当前扫描快照…')
    } catch (err: any) {
      notify('err', err.message)
    }
  }

  const runSandboxDrill = async (drill: string) => {
    setLoading(true)
    try {
      const res = await apiPost('/api/sandbox/drill', { drill })
      notify('ok', res.message)
      await refreshAll()
    } catch (err: any) {
      notify('err', err.message)
    } finally {
      setLoading(false)
    }
  }

  const toggleVolumeAuth = async (vol: any) => {
    try {
      const res = await apiPost('/api/volumes/authorize', {
        volume_id: vol.volume_id,
        authorized: !vol.write_authorized,
      })
      notify(
        'ok',
        `卷 [${vol.drive_letter} ${vol.label}] 已切换为：${res.volume.write_authorized ? '允许受控备份清理' : '默认只读保护'}`
      )
      await refreshAll(vol.volume_id)
    } catch (err: any) {
      notify('err', err.message)
    }
  }

  const updateRulePolicy = async (ruleId: string, patch: any) => {
    if (!selectedVolId) return
    try {
      await apiPost('/api/rules/policy', {
        volume_id: selectedVolId,
        rule_id: ruleId,
        ...patch,
      })
      notify('ok', '规则策略与授权状态已更新')
      await refreshAll(selectedVolId)
    } catch (err: any) {
      notify('err', err.message)
    }
  }

  const runDuplicateFinder = async () => {
    if (dupVolIds.length === 0) {
      notify('warn', '请至少勾选一个已生成快照的卷进行内容查重')
      return
    }
    setLoading(true)
    try {
      const res = await apiPost('/api/duplicates/scan', {
        volume_ids: dupVolIds,
        min_size_bytes: 128,
      })
      setDupResult(res)
      setSelectedDupFiles([])
      notify(
        'ok',
        `查重完成：发现 ${res.group_count} 组内容 SHA-256 完全一致的重复簇（识别并剔除同卷硬链接 ${res.hardlink_siblings_detected} 项），预计可释放 ${formatBytes(res.total_reclaimable_bytes)}。`
      )
    } catch (err: any) {
      notify('err', err.message)
    } finally {
      setLoading(false)
    }
  }

  const executeConfirmedDangerAction = async () => {
    if (!dangerModal) return
    setLoading(true)
    try {
      if (dangerModal.kind === 'rule_cleanup' || dangerModal.kind === 'manual_cleanup') {
        const res = await apiPost('/api/cleanup/execute', dangerModal.payload)
        notify(
          'ok',
          `安全清理成功：已删除 ${res.deleted_count} 项，原始释放 ${formatBytes(res.gross_freed_bytes)}，同盘备份扣除 ${formatBytes(res.backup_occupied_bytes)}，净释放 ${formatBytes(res.net_freed_bytes)}（备份号 ${res.backup_id} 已验证）。`
        )
        setSelectedManualFiles([])
        setSelectedDupFiles([])
      } else if (dangerModal.kind === 'restore') {
        const res = await apiPost('/api/backups/restore', dangerModal.payload)
        notify(
          res.partial_failure ? 'warn' : 'ok',
          `备份还原完成：恢复 ${res.restored_count} 项，同名不覆盖跳过 ${res.skipped_conflicts.length} 项，失败 ${res.failed_items.length} 项。`
        )
      }
      setDangerModal(null)
      await refreshAll()
    } catch (err: any) {
      notify('err', `安全护栏已中止操作（原件完好保留）：${err.message}`)
      setDangerModal(null)
      await refreshAll()
    } finally {
      setLoading(false)
    }
  }

  const openBackupBrowser = async (backupId: string) => {
    try {
      const res = await apiGet(`/api/backups/${encodeURIComponent(backupId)}/browse`)
      setBrowsingBackup(res)
      setSelectedRestoreArcs((res.manifest?.files || []).map((f: any) => f.arcname))
    } catch (err: any) {
      notify('err', err.message)
    }
  }

  const currentVol = volDetail?.volume || overview?.volumes?.find((v: any) => v.volume_id === selectedVolId)

  const totalSandboxReclaim = useMemo(() => {
    if (!volDetail?.recommendations) return 0
    return volDetail.recommendations.reduce((acc: number, r: any) => acc + (r.reclaim_bytes || 0), 0)
  }, [volDetail])

  // 计算 macOS 风格多段彩色分类储存容量条分段
  const segmentedStorageData = useMemo(() => {
    const breakdown: any[] = volDetail?.latest_snapshot?.type_breakdown || []
    const scanned = volDetail?.latest_snapshot?.scanned_bytes || 0
    if (!scanned || breakdown.length === 0) return []
    const top = breakdown.slice(0, 5)
    const restBytes = breakdown.slice(5).reduce((s, x) => s + (x.bytes || 0), 0)
    const list = top.map((item, i) => ({
      name: item.type_group,
      bytes: item.bytes,
      pct: Math.max(2, (item.bytes / scanned) * 100),
      color: STORAGE_BAR_COLORS[i % STORAGE_BAR_COLORS.length],
    }))
    if (restBytes > 0) {
      list.push({
        name: '其他资料',
        bytes: restBytes,
        pct: Math.max(2, (restBytes / scanned) * 100),
        color: '#aeaeb2',
      })
    }
    return list
  }, [volDetail])

  const pageTitle = NAV_ITEMS[navIdx]?.label || '储存空间总览'

  return (
    <div
      className={cn(
        'min-h-screen text-[#1d1d1f]',
        reduceMotion && 'reduce-motion',
        uiScale === '110' && 'text-[108%]'
      )}
    >
      <div className="apple-backdrop" aria-hidden="true" />

      <div className="mx-auto grid min-h-screen max-w-[1640px] grid-cols-1 lg:grid-cols-[260px_minmax(0,1fr)]">
        {/* ==================== 左侧 macOS 毛玻璃侧边栏 ==================== */}
        <aside className="apple-sidebar flex flex-col justify-between p-4 lg:sticky lg:top-0 lg:h-screen lg:overflow-y-auto">
          <div className="space-y-5">
            {/* 品牌区：克制纯蓝图标 + 清晰中文标题 */}
            <div className="flex items-center gap-3 px-2 pt-1 pb-3 border-b border-black/[0.06]">
              <div
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[10px] bg-gradient-to-b from-[#2f95ff] to-[#0071e3] text-[15px] font-semibold text-white shadow-[0_3px_10px_rgba(0,113,227,0.28),inset_0_1px_0_rgba(255,255,255,0.4)]"
                aria-hidden="true"
              >
                迹
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-1.5">
                  <span className="text-[16px] font-semibold tracking-[-0.02em] text-[#1d1d1f]">盘迹</span>
                  <span className="text-[12px] font-medium text-[#86868b]">DiskTrace</span>
                </div>
                <div className="text-[11px] text-[#6e7781]">本地离线磁盘管家 · V1.0</div>
              </div>
            </div>

            {/* 主导航：复用 Motion Primitives AnimatedBackground，换装苹果浅蓝选中态 */}
            <nav aria-label="主导航">
              <div className="mb-1.5 px-2.5 text-[11px] font-medium text-[#86868b]">工作区</div>
              <div className="flex flex-col gap-0.5">
                <AnimatedBackground
                  value={NAV_ITEMS[navIdx].id}
                  onValueChange={(id) => {
                    const found = NAV_ITEMS.find((n) => n.id === id)
                    if (found) setNavIdx(found.idx)
                  }}
                  className="rounded-[10px] bg-white shadow-[0_1px_3px_rgba(15,28,46,0.08),0_0_0_1px_rgba(15,28,46,0.05)]"
                >
                  {NAV_ITEMS.map((item) => {
                    const Icon = item.icon
                    const active = navIdx === item.idx
                    return (
                      <button
                        key={item.id}
                        data-id={item.id}
                        type="button"
                        className={cn(
                          'w-full rounded-[10px] px-3 py-2 text-left text-[13.5px] font-medium transition-colors',
                          active ? 'text-[#0071e3]' : 'text-[#44546a] hover:text-[#1d1d1f]'
                        )}
                      >
                        <Icon className={cn('h-4 w-4 shrink-0', active ? 'text-[#0071e3]' : 'text-[#6e7781]')} strokeWidth={1.75} />
                        <span className="flex-1 truncate">{item.label}</span>
                        <kbd className="rounded bg-black/[0.04] px-1.5 py-0.5 font-sans text-[10px] text-[#86868b]">
                          {item.shortcut.replace('Alt+', '⌥')}
                        </kbd>
                      </button>
                    )
                  })}
                </AnimatedBackground>
              </div>
            </nav>

            {/* 侧边栏卷选择器（仿 macOS 访达侧栏位置列表） */}
            <div>
              <div className="mb-1.5 flex items-center justify-between px-2.5">
                <span className="text-[11px] font-medium text-[#86868b]">磁盘与位置</span>
                <button
                  type="button"
                  onClick={scanAllSandboxVolumes}
                  className="text-[11px] font-medium text-[#0071e3] hover:underline"
                >
                  扫描沙箱
                </button>
              </div>
              <div className="flex flex-col gap-1">
                {(overview?.volumes || []).map((v: any) => {
                  const selected = selectedVolId === v.volume_id
                  return (
                    <button
                      key={v.volume_id}
                      type="button"
                      onClick={() => setSelectedVolId(v.volume_id)}
                      className={cn(
                        'flex items-center justify-between gap-2 rounded-[10px] px-2.5 py-2 text-left text-[12.5px] transition-colors',
                        selected
                          ? 'bg-[#0071e3]/10 font-medium text-[#0071e3]'
                          : 'text-[#3c4654] hover:bg-black/[0.035]'
                      )}
                    >
                      <div className="flex min-w-0 items-center gap-2">
                        {v.is_removable ? (
                          <Usb className="h-3.5 w-3.5 shrink-0 opacity-75" />
                        ) : (
                          <HardDrive className="h-3.5 w-3.5 shrink-0 opacity-75" />
                        )}
                        <div className="min-w-0">
                          <div className="truncate">
                            {v.drive_letter} {v.label}
                          </div>
                          <div className="text-[10.5px] text-[#86868b] tabular-nums">{formatBytes(v.used_bytes)}</div>
                        </div>
                      </div>
                      <span
                        className={cn(
                          'shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium',
                          v.is_virtual_test
                            ? v.write_authorized
                              ? 'bg-[#e7f7ee] text-[#1b8a4b]'
                              : 'bg-[#fef4e5] text-[#b26b00]'
                            : 'bg-black/[0.05] text-[#6e7781]'
                        )}
                      >
                        {v.is_virtual_test ? (v.write_authorized ? '已授权' : '只读') : '只读锁'}
                      </span>
                    </button>
                  )
                })}
              </div>
            </div>
          </div>

          {/* 侧边栏底部：真实净释放账本 + 纯本地状态 */}
          <div className="mt-6 space-y-3 border-t border-black/[0.06] pt-4">
            {overview?.stats && (
              <div className="rounded-[12px] border border-black/[0.06] bg-white/80 p-3 text-[12px] shadow-[0_1px_2px_rgba(0,0,0,0.03)]">
                <div className="mb-1.5 flex items-center gap-1.5 font-medium text-[#1d1d1f]">
                  <Database className="h-3.5 w-3.5 text-[#0071e3]" />
                  真实净释放账本
                </div>
                <div className="space-y-1 text-[#515864] tabular-nums">
                  <div className="flex justify-between">
                    <span>原始清理</span>
                    <span>{formatBytes(overview.stats.gross_freed_bytes)}</span>
                  </div>
                  <div className="flex justify-between">
                    <span>活跃备份扣除</span>
                    <span className="text-[#b26b00]">-{formatBytes(overview.stats.backup_occupied_bytes)}</span>
                  </div>
                  <div className="flex justify-between border-t border-black/[0.06] pt-1 font-semibold text-[#1b8a4b]">
                    <span>净释放空间</span>
                    <span>{formatBytes(overview.stats.net_freed_bytes)}</span>
                  </div>
                </div>
              </div>
            )}

            <div className="space-y-1 px-1 text-[11.5px] text-[#6e7781]">
              <div className="flex items-center gap-2 font-medium text-[#3c4654]">
                <span className="h-2 w-2 rounded-full bg-[#34c759]" />
                纯本地离线 · 零 AI · 免登录
              </div>
              <div>本机真实物理盘强制只读保护</div>
            </div>
          </div>
        </aside>

        {/* ==================== 右侧苹果风主工作画布 ==================== */}
        <div className="flex min-w-0 flex-col">
          {/* 顶部轻量工具栏（仿 macOS 窗口标题栏） */}
          <header className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-3 border-b border-black/[0.06] bg-[#f2f5f9]/85 px-6 py-3.5 backdrop-blur-xl">
            <div className="flex items-center gap-3">
              <h1 className="text-[20px] font-semibold tracking-[-0.02em] text-[#1d1d1f]">{pageTitle}</h1>
              {currentVol && (
                <span className="rounded-full border border-black/[0.07] bg-white/80 px-2.5 py-0.5 text-[12px] text-[#515864]">
                  当前卷：{currentVol.drive_letter} {currentVol.label}
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2 text-[12px]">
              {overview?.runtime_conditions && (
                <div className="hidden items-center gap-2.5 rounded-full border border-black/[0.07] bg-white/80 px-3 py-1.5 text-[#515864] md:flex">
                  <span className="flex items-center gap-1">
                    <BatteryCharging
                      className={cn(
                        'h-3.5 w-3.5',
                        overview.runtime_conditions.on_battery ? 'text-[#f59e0b]' : 'text-[#34c759]'
                      )}
                    />
                    {overview.runtime_conditions.on_battery ? '电池供电' : '交流电源'}
                  </span>
                  <span className="text-black/15">·</span>
                  <span className="flex items-center gap-1">
                    <Gamepad2 className="h-3.5 w-3.5 text-[#86868b]" />
                    {overview.runtime_conditions.game_running ? '游戏免打扰中' : '未运行游戏'}
                  </span>
                  <span className="text-black/15">·</span>
                  <span>{overview.seven_zip_available ? '7-Zip 已就绪' : '标准 ZIP'}</span>
                </div>
              )}

              <button
                type="button"
                onClick={() => setUiScale(uiScale === '100' ? '110' : '100')}
                className="rounded-[9px] border border-black/[0.08] bg-white/85 px-2.5 py-1.5 font-medium text-[#3c4654] shadow-[0_1px_1px_rgba(0,0,0,0.03)] transition-colors hover:bg-white"
              >
                字号 {uiScale}%
              </button>
              <button
                type="button"
                onClick={() => setReduceMotion(!reduceMotion)}
                aria-pressed={reduceMotion}
                className={cn(
                  'rounded-[9px] border px-2.5 py-1.5 font-medium shadow-[0_1px_1px_rgba(0,0,0,0.03)] transition-colors',
                  reduceMotion
                    ? 'border-[#0071e3]/30 bg-[#0071e3]/10 text-[#0071e3]'
                    : 'border-black/[0.08] bg-white/85 text-[#3c4654] hover:bg-white'
                )}
              >
                {reduceMotion ? '已减少动画' : '减少动画'}
              </button>
              <button
                type="button"
                onClick={() => refreshAll()}
                className="inline-flex items-center gap-1.5 rounded-[9px] border border-black/[0.08] bg-white px-3 py-1.5 font-medium text-[#1d1d1f] shadow-[0_1px_2px_rgba(0,0,0,0.04)] transition-colors hover:bg-[#f9fbfd]"
              >
                <RefreshCw className={cn('h-3.5 w-3.5 text-[#0071e3]', loading && 'animate-spin')} />
                刷新
              </button>
            </div>
          </header>

          {/* 全局扫描进度条与轻量操作通知条 */}
          <div className="px-6 pt-4">
            {activeScanTask && activeScanTask.status === 'running' && (
              <div className="apple-card mb-4 flex flex-wrap items-center justify-between gap-4 rounded-[14px] px-4 py-3">
                <div className="min-w-[260px] flex-1">
                  <HaloProgress
                    value={null}
                    tone="blue"
                    label={`正在只读分析卷 [${activeScanTask.volume_id}] · 已扫描 ${activeScanTask.scanned_files} 个文件 (${formatBytes(activeScanTask.scanned_bytes)})，跳过 ${activeScanTask.skipped_count} 项`}
                    rightText={`${activeScanTask.elapsed_ms} ms`}
                  />
                  <p className="mt-1 truncate text-[11.5px] text-[#6e7781]">当前路径：{activeScanTask.current_path}</p>
                </div>
                <button
                  type="button"
                  onClick={cancelRunningScan}
                  className="inline-flex items-center gap-1 rounded-[9px] border border-[#d70015]/25 bg-[#fdecee] px-3 py-1.5 text-[12px] font-medium text-[#d70015] hover:bg-[#fbd7dc]"
                >
                  <XCircle className="h-3.5 w-3.5" />
                  取消扫描
                </button>
              </div>
            )}

            {banner && (
              <div
                role="status"
                className={cn(
                  'mb-4 flex items-center justify-between gap-3 rounded-[12px] border px-4 py-2.5 text-[13px]',
                  banner.tone === 'ok' && 'border-[#1b8a4b]/20 bg-[#edf8f1] text-[#146c3a]',
                  banner.tone === 'warn' && 'border-[#b26b00]/20 bg-[#fef6e7] text-[#8a5200]',
                  banner.tone === 'err' && 'border-[#d70015]/20 bg-[#fdecee] text-[#b42318]'
                )}
              >
                <div className="flex items-center gap-2">
                  {banner.tone === 'ok' ? (
                    <CheckCircle2 className="h-4 w-4 shrink-0" />
                  ) : (
                    <AlertTriangle className="h-4 w-4 shrink-0" />
                  )}
                  <span>{banner.text}</span>
                </div>
                <button
                  type="button"
                  onClick={() => setBanner(null)}
                  className="text-[12px] font-medium opacity-70 hover:opacity-100"
                >
                  关闭
                </button>
              </div>
            )}
          </div>

          {/* 主视图内容区 */}
          <main className="flex-1 px-6 pb-10">
            <TransitionPanel activeIndex={navIdx} reduceMotionOverride={reduceMotion}>
              {[
                /* ==================== TAB 0: 苹果风储存空间总览 ==================== */
                <div key="tab-overview" className="space-y-6">
                  {/* 核心焦点模块：macOS 储存空间多段可视化横条 + 四项关键数字 */}
                  <div className="apple-card rounded-[20px] p-6">
                    <div className="flex flex-wrap items-start justify-between gap-4">
                      <div>
                        <div className="text-[12px] font-medium text-[#6e7781]">当前聚焦卷储存构成</div>
                        <div className="mt-1 flex flex-wrap items-baseline gap-2.5">
                          <h2 className="text-[22px] font-semibold tracking-[-0.02em] text-[#1d1d1f]">
                            {currentVol ? `${currentVol.drive_letter} ${currentVol.label}` : '请选择磁盘卷'}
                          </h2>
                          {currentVol && (
                            <span className="text-[13px] text-[#6e7781] tabular-nums">
                              已用 {formatBytes(currentVol.used_bytes)} / 总计 {formatBytes(currentVol.total_bytes)} · 可用{' '}
                              {formatBytes(currentVol.free_bytes)}
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={scanAllSandboxVolumes}
                          className="inline-flex items-center gap-1.5 rounded-[10px] bg-[#0071e3] px-4 py-2 text-[13px] font-medium text-white shadow-[0_2px_8px_rgba(0,113,227,0.28)] transition-colors hover:bg-[#005ec0]"
                        >
                          <Play className="h-3.5 w-3.5 fill-current" />
                          1. 扫描全部隔离测试卷
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowDrillDrawer(!showDrillDrawer)}
                          className="inline-flex items-center gap-1.5 rounded-[10px] border border-black/[0.09] bg-white px-3.5 py-2 text-[13px] font-medium text-[#3c4654] hover:bg-[#f5f7fa]"
                        >
                          <SlidersHorizontal className="h-3.5 w-3.5 text-[#6e7781]" />
                          {showDrillDrawer ? '收起沙箱故障演练' : '隔离验收演练工具'}
                        </button>
                      </div>
                    </div>

                    {/* 标志性 macOS 多段彩色储存空间横条 */}
                    <div className="mt-5">
                      <div className="flex h-6 w-full overflow-hidden rounded-[8px] bg-[#e5eaf0] p-[2px]">
                        {segmentedStorageData.length > 0 ? (
                          segmentedStorageData.map((seg, i) => (
                            <div
                              key={seg.name}
                              title={`${seg.name}: ${formatBytes(seg.bytes)}`}
                              style={{ width: `${seg.pct}%`, backgroundColor: seg.color }}
                              className={cn(
                                'h-full transition-all duration-300',
                                i === 0 && 'rounded-l-[6px]',
                                i === segmentedStorageData.length - 1 && 'rounded-r-[6px]',
                                i > 0 && 'ml-[2px]'
                              )}
                            />
                          ))
                        ) : (
                          <div
                            className="h-full rounded-[6px] bg-[#0071e3] transition-all duration-300"
                            style={{
                              width: `${currentVol && currentVol.total_bytes > 0 ? Math.max(3, Math.round((currentVol.used_bytes / currentVol.total_bytes) * 100)) : 5}%`,
                            }}
                          />
                        )}
                      </div>

                      {/* 图例 */}
                      <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1.5 text-[12px] text-[#515864]">
                        {segmentedStorageData.length > 0 ? (
                          segmentedStorageData.map((seg) => (
                            <span key={seg.name} className="inline-flex items-center gap-1.5">
                              <span className="h-2.5 w-2.5 rounded-[3px]" style={{ backgroundColor: seg.color }} />
                              <span>{seg.name}</span>
                              <span className="text-[#86868b] tabular-nums">{formatBytes(seg.bytes)}</span>
                            </span>
                          ))
                        ) : (
                          <span className="text-[#86868b]">点击「1. 扫描全部隔离测试卷」即可展示当前卷各文件类型与软件归属的真实占比分段。</span>
                        )}
                      </div>
                    </div>

                    {/* 四个克制、清晰的统计摘要格 */}
                    <div className="mt-6 grid grid-cols-2 gap-4 border-t border-black/[0.06] pt-5 sm:grid-cols-4">
                      <div>
                        <div className="text-[12px] text-[#6e7781]">物理硬盘 / 分区卷</div>
                        <div className="mt-1 flex items-baseline gap-1 text-[24px] font-semibold tracking-[-0.02em] text-[#1d1d1f]">
                          <AnimatedNumber value={overview?.physical_disks?.length || 0} reduceMotionOverride={reduceMotion} />
                          <span className="text-[13px] font-normal text-[#86868b]">盘 /</span>
                          <AnimatedNumber value={overview?.volumes?.length || 0} reduceMotionOverride={reduceMotion} />
                          <span className="text-[13px] font-normal text-[#86868b]">卷</span>
                        </div>
                      </div>

                      <div>
                        <div className="text-[12px] text-[#6e7781]">可解释白名单建议回收</div>
                        <div className="mt-1 text-[24px] font-semibold tracking-[-0.02em] text-[#0071e3] tabular-nums">
                          {formatBytes(totalSandboxReclaim)}
                        </div>
                      </div>

                      <div>
                        <div className="text-[12px] text-[#6e7781]">活跃可验证备份包</div>
                        <div className="mt-1 flex items-baseline gap-1.5 text-[24px] font-semibold tracking-[-0.02em] text-[#1d1d1f]">
                          <AnimatedNumber value={overview?.backup_summary?.active_count || 0} reduceMotionOverride={reduceMotion} />
                          <span className="text-[12px] font-normal text-[#86868b]">
                            ({overview?.backup_summary?.important_locked_count || 0} 锁定)
                          </span>
                        </div>
                      </div>

                      <div>
                        <div className="text-[12px] text-[#6e7781]">日 / 周 / 月计划排期</div>
                        <div className="mt-1 flex items-baseline gap-1 text-[24px] font-semibold tracking-[-0.02em] text-[#1d1d1f]">
                          <AnimatedNumber value={schedules.length} reduceMotionOverride={reduceMotion} />
                          <span className="text-[13px] font-normal text-[#86868b]">项</span>
                        </div>
                      </div>
                    </div>

                    {/* 可折叠隔离沙箱故障演练条（默认整洁收起或展开供验收一键触发） */}
                    {showDrillDrawer && (
                      <div className="mt-5 rounded-[12px] border border-black/[0.07] bg-[#f5f7fa] p-3.5">
                        <div className="mb-2 text-[12px] font-medium text-[#515864]">
                          隔离沙箱边缘故障演练（仅作用于虚构测试卷，绝不触碰真实磁盘）
                        </div>
                        <div className="flex flex-wrap gap-2 text-[12px]">
                          <button
                            type="button"
                            onClick={() => runSandboxDrill('add_growth')}
                            className="rounded-[8px] border border-black/[0.08] bg-white px-3 py-1.5 font-medium text-[#1d1d1f] hover:bg-[#eef3f8]"
                          >
                            注入突增日志样本
                          </button>
                          <button
                            type="button"
                            onClick={() => runSandboxDrill('drift_usb_letter')}
                            className="rounded-[8px] border border-black/[0.08] bg-white px-3 py-1.5 font-medium text-[#1d1d1f] hover:bg-[#eef3f8]"
                          >
                            模拟 U 盘盘符漂移
                          </button>
                          <button
                            type="button"
                            onClick={() => runSandboxDrill('swap_new_usb_same_letter')}
                            className="rounded-[8px] border border-[#b26b00]/25 bg-[#fef6e7] px-3 py-1.5 font-medium text-[#8a5200] hover:bg-[#fceccd]"
                          >
                            模拟换新 U 盘复用 U:
                          </button>
                          <button
                            type="button"
                            onClick={() => runSandboxDrill('low_space_target')}
                            className="rounded-[8px] border border-[#d70015]/25 bg-[#fdecee] px-3 py-1.5 font-medium text-[#b42318] hover:bg-[#fad7dc]"
                          >
                            模拟备份盘低空间(1KB)
                          </button>
                          <button
                            type="button"
                            onClick={() => runSandboxDrill('normal_space_target')}
                            className="rounded-[8px] border border-black/[0.08] bg-white px-3 py-1.5 font-medium text-[#1d1d1f] hover:bg-[#eef3f8]"
                          >
                            恢复备份盘空间
                          </button>
                          <button
                            type="button"
                            onClick={() => runSandboxDrill('reset')}
                            className="rounded-[8px] border border-black/[0.08] bg-white px-3 py-1.5 font-medium text-[#6e7781] hover:text-[#1d1d1f]"
                          >
                            重置全部沙箱样本
                          </button>
                        </div>
                      </div>
                    )}
                  </div>

                  {/* 全部本地磁盘与隔离卷卡片（复用 React Bits SpotlightCard 浅色毛玻璃改造版） */}
                  <div>
                    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-[15px] font-semibold text-[#1d1d1f]">全部本地磁盘与隔离测试卷</h3>
                      <div className="flex items-center gap-2 text-[12px]">
                        <input
                          type="text"
                          value={customDirInput}
                          onChange={(e) => setCustomDirInput(e.target.value)}
                          placeholder="输入指定本地目录绝对路径（只读分析）"
                          className="w-64 rounded-[9px] border border-black/[0.1] bg-white/90 px-3 py-1.5 text-[12px] text-[#1d1d1f] placeholder:text-[#86868b]"
                        />
                        <button
                          type="button"
                          onClick={async () => {
                            if (!customDirInput.trim()) return
                            try {
                              const r = await apiPost('/api/custom-dirs', { path: customDirInput.trim() })
                              setCustomDirInput('')
                              notify('ok', `已挂载自选分析目录 (${r.dir_id})`)
                              refreshAll(r.dir_id)
                            } catch (err: any) {
                              notify('err', err.message)
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded-[9px] border border-black/[0.09] bg-white px-3 py-1.5 font-medium text-[#1d1d1f] hover:bg-[#f5f7fa]"
                        >
                          <FolderPlus className="h-3.5 w-3.5 text-[#0071e3]" />
                          添加目录
                        </button>
                      </div>
                    </div>

                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                      {(overview?.volumes || []).map((v: any) => {
                        const usedPct = v.total_bytes > 0 ? Math.round((v.used_bytes / v.total_bytes) * 100) : 0
                        return (
                          <SpotlightCard
                            key={v.volume_id}
                            className={cn(selectedVolId === v.volume_id && 'ring-2 ring-[#0071e3]/35')}
                          >
                            <div className="flex items-start justify-between gap-3">
                              <div className="flex items-center gap-3">
                                <div
                                  className={cn(
                                    'flex h-10 w-10 shrink-0 items-center justify-center rounded-[11px]',
                                    v.is_removable
                                      ? 'bg-[#fef4e5] text-[#b26b00]'
                                      : v.is_virtual_test
                                        ? 'bg-[#e8f2fd] text-[#0071e3]'
                                        : 'bg-[#eef1f5] text-[#515864]'
                                  )}
                                >
                                  {v.is_removable ? <Usb className="h-5 w-5" /> : <HardDrive className="h-5 w-5" />}
                                </div>
                                <div>
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="text-[15px] font-semibold text-[#1d1d1f]">
                                      {v.drive_letter} {v.label}
                                    </span>
                                    <span className="rounded-full bg-black/[0.05] px-2 py-0.5 text-[11px] text-[#515864]">
                                      {v.drive_type_label}
                                    </span>
                                  </div>
                                  <div className="mt-0.5 text-[12px] text-[#6e7781]">
                                    {v.physical_disk_model} · 卷序列号 <span className="font-mono text-[#3c4654]">{v.serial_hex}</span>
                                  </div>
                                </div>
                              </div>

                              <div className="flex items-center gap-1.5">
                                <button
                                  type="button"
                                  onClick={() => startScan(v.volume_id)}
                                  disabled={!v.is_supported}
                                  className="rounded-[8px] border border-[#0071e3]/25 bg-[#0071e3]/8 px-2.5 py-1.5 text-[12px] font-medium text-[#0071e3] hover:bg-[#0071e3]/15 disabled:opacity-40"
                                >
                                  只读扫描
                                </button>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setSelectedVolId(v.volume_id)
                                    setNavIdx(1)
                                  }}
                                  className="inline-flex items-center rounded-[8px] border border-black/[0.08] bg-white px-2.5 py-1.5 text-[12px] font-medium text-[#3c4654] hover:bg-[#f5f7fa]"
                                >
                                  详情
                                  <ChevronRight className="h-3.5 w-3.5 text-[#86868b]" />
                                </button>
                              </div>
                            </div>

                            {v.drift_notice && (
                              <div className="mt-3 rounded-[10px] border border-[#b26b00]/20 bg-[#fef6e7] px-3 py-2 text-[12px] text-[#8a5200]">
                                {v.drift_notice}
                              </div>
                            )}

                            <div className="mt-4">
                              <HaloProgress
                                value={usedPct}
                                max={100}
                                tone={usedPct > 85 ? 'rose' : usedPct > 70 ? 'amber' : 'blue'}
                                label={`已用 ${formatBytes(v.used_bytes)} / ${formatBytes(v.total_bytes)}`}
                                rightText={`可用 ${formatBytes(v.free_bytes)} (${usedPct}%)`}
                              />
                            </div>

                            <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 border-t border-black/[0.06] pt-3 text-[12px] text-[#6e7781]">
                              <span>
                                {v.latest_snapshot
                                  ? `最近快照：${v.latest_snapshot.total_files} 个文件 · ${formatTime(v.latest_snapshot.created_at)}`
                                  : '尚未扫描快照'}
                              </span>

                              {v.is_virtual_test ? (
                                <button
                                  type="button"
                                  onClick={() => toggleVolumeAuth(v)}
                                  className={cn(
                                    'inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11.5px] font-medium transition-colors',
                                    v.write_authorized
                                      ? 'bg-[#e7f7ee] text-[#1b8a4b] hover:bg-[#d7f1e2]'
                                      : 'bg-[#fef4e5] text-[#b26b00] hover:bg-[#fce9cc]'
                                  )}
                                >
                                  {v.write_authorized ? <Unlock className="h-3 w-3" /> : <Lock className="h-3 w-3" />}
                                  {v.write_authorized ? '卷写授权已开通' : '默认只读 · 点击授权'}
                                </button>
                              ) : (
                                <span className="inline-flex items-center gap-1 text-[#86868b]">
                                  <Lock className="h-3 w-3" />
                                  真实盘只读锁
                                </span>
                              )}
                            </div>
                          </SpotlightCard>
                        )
                      })}
                    </div>
                  </div>
                </div>,

                /* ==================== TAB 1: 磁盘详情、软件归属排行、快照差异与大小文件筛选 ==================== */
                <div key="tab-detail" className="space-y-5">
                  <div className="apple-card flex flex-wrap items-center justify-between gap-3 rounded-[16px] p-5">
                    <div>
                      <h2 className="text-[17px] font-semibold text-[#1d1d1f]">
                        {currentVol ? `${currentVol.drive_letter} ${currentVol.label}` : '请选择卷'}
                      </h2>
                      <p className="mt-0.5 text-[12px] text-[#6e7781]">
                        卷唯一身份 <code className="rounded bg-black/[0.05] px-1.5 py-0.5 text-[#1d1d1f]">{currentVol?.volume_id}</code> · 挂载路径 {currentVol?.mount_point}
                      </p>
                    </div>
                    {currentVol && (
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => runSandboxDrill('add_growth')}
                          className="rounded-[9px] border border-black/[0.09] bg-white px-3 py-2 text-[12.5px] font-medium text-[#3c4654] hover:bg-[#f5f7fa]"
                        >
                          注入突增日志样本
                        </button>
                        <button
                          type="button"
                          onClick={() => startScan(currentVol.volume_id, '详情页手动生成新快照')}
                          className="inline-flex items-center gap-1.5 rounded-[9px] bg-[#0071e3] px-3.5 py-2 text-[12.5px] font-medium text-white shadow-[0_2px_6px_rgba(0,113,227,0.25)] hover:bg-[#005ec0]"
                        >
                          <RefreshCw className="h-3.5 w-3.5" />
                          生成新快照 (对比增量)
                        </button>
                      </div>
                    )}
                  </div>

                  {!volDetail?.latest_snapshot ? (
                    <div className="apple-card rounded-[16px] p-12 text-center text-[14px] text-[#6e7781]">
                      当前卷尚未生成只读快照，请点击右上角「生成新快照」或返回总览扫描沙箱卷。
                    </div>
                  ) : (
                    <DirectionAwareTabs
                      reduceMotionOverride={reduceMotion}
                      tabs={[
                        {
                          id: 0,
                          label: '目录与软件归属排行',
                          content: (
                            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                              <div className="apple-card rounded-[16px] p-5">
                                <h3 className="mb-4 text-[15px] font-semibold text-[#1d1d1f]">顶层目录空间占用</h3>
                                <div className="space-y-3">
                                  {(volDetail.latest_snapshot.dir_rank || []).map((d: any) => (
                                    <HaloProgress
                                      key={d.dir_name}
                                      value={Math.round((d.ratio || 0) * 100)}
                                      max={100}
                                      tone="blue"
                                      label={`${d.dir_name} (${d.file_count} 项)`}
                                      rightText={`${formatBytes(d.bytes)} · ${((d.ratio || 0) * 100).toFixed(1)}%`}
                                    />
                                  ))}
                                </div>
                              </div>

                              <div className="apple-card rounded-[16px] p-5">
                                <h3 className="mb-4 text-[15px] font-semibold text-[#1d1d1f]">软件与资产归属排行</h3>
                                <div className="divide-y divide-black/[0.06] rounded-[12px] border border-black/[0.06] bg-white/75">
                                  {(volDetail.latest_snapshot.app_rank || []).map((a: any) => (
                                    <div key={a.app_owner} className="flex items-center justify-between px-3.5 py-2.5 text-[13px]">
                                      <div>
                                        <div className="flex items-center gap-2 font-medium">
                                          <span className={a.is_unknown ? 'text-[#b26b00]' : 'text-[#1d1d1f]'}>
                                            {a.app_owner}
                                          </span>
                                          <span
                                            className={cn(
                                              'rounded-full px-2 py-0.5 text-[10.5px] font-medium',
                                              a.is_unknown
                                                ? 'bg-[#fef4e5] text-[#b26b00]'
                                                : 'bg-black/[0.05] text-[#515864]'
                                            )}
                                          >
                                            {a.is_unknown ? '归属不明 · 默认保护' : a.category}
                                          </span>
                                        </div>
                                        <div className="text-[11.5px] text-[#86868b]">{a.file_count} 个文件</div>
                                      </div>
                                      <div className="font-mono text-[13px] font-medium text-[#1d1d1f] tabular-nums">
                                        {formatBytes(a.bytes)}
                                      </div>
                                    </div>
                                  ))}
                                </div>

                                <div className="mt-4 rounded-[12px] border border-black/[0.07] bg-[#f5f7fa] p-3.5 text-[12px]">
                                  <div className="font-medium text-[#1d1d1f]">
                                    扫描跳过与无权限/联接点遗漏说明（共 {volDetail.latest_snapshot.skipped_count} 项）
                                  </div>
                                  {(volDetail.latest_snapshot.skipped_reasons || []).length === 0 ? (
                                    <p className="mt-1 text-[#6e7781]">本次扫描无任何权限受限或符号链接跳过项。</p>
                                  ) : (
                                    <ul className="mt-1.5 max-h-28 space-y-1 overflow-auto text-[11.5px] text-[#8a5200]">
                                      {volDetail.latest_snapshot.skipped_reasons.map((s: any, idx: number) => (
                                        <li key={idx}>
                                          • <code className="text-[#515864]">{s.path}</code> — {s.reason}
                                        </li>
                                      ))}
                                    </ul>
                                  )}
                                </div>
                              </div>
                            </div>
                          ),
                        },
                        {
                          id: 1,
                          label: '快照差异时间线与异常增长',
                          content: (
                            <div className="apple-card space-y-4 rounded-[16px] p-5">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <h3 className="flex items-center gap-2 text-[15px] font-semibold text-[#1d1d1f]">
                                  <History className="h-4 w-4 text-[#0071e3]" />
                                  历史快照时间线（共 {volDetail.snapshots?.length || 0} 次）
                                </h3>
                              </div>

                              {!volDetail.diff_with_previous ? (
                                <p className="text-[13px] text-[#6e7781]">
                                  当前仅有 1 份快照。注入突增样本或执行清理后点击右上角「生成新快照」，即可查看两次快照的空间变化与异常膨胀目录。
                                </p>
                              ) : (
                                <div className="space-y-4 text-[13px]">
                                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                                    <div className="rounded-[12px] border border-black/[0.06] bg-white p-4">
                                      <div className="text-[12px] text-[#6e7781]">总占用净变化</div>
                                      <div
                                        className={cn(
                                          'mt-1 text-[20px] font-semibold tabular-nums',
                                          volDetail.diff_with_previous.total_delta_bytes > 0
                                            ? 'text-[#d70015]'
                                            : 'text-[#1b8a4b]'
                                        )}
                                      >
                                        {volDetail.diff_with_previous.total_delta_bytes > 0 ? '+' : ''}
                                        {formatBytes(volDetail.diff_with_previous.total_delta_bytes)}
                                      </div>
                                    </div>
                                    <div className="rounded-[12px] border border-black/[0.06] bg-white p-4">
                                      <div className="text-[12px] text-[#6e7781]">新增文件</div>
                                      <div className="mt-1 text-[20px] font-semibold text-[#b26b00] tabular-nums">
                                        +{volDetail.diff_with_previous.added_count} 项 ({formatBytes(volDetail.diff_with_previous.added_bytes)})
                                      </div>
                                    </div>
                                    <div className="rounded-[12px] border border-black/[0.06] bg-white p-4">
                                      <div className="text-[12px] text-[#6e7781]">减少/已清理文件</div>
                                      <div className="mt-1 text-[20px] font-semibold text-[#1b8a4b] tabular-nums">
                                        -{volDetail.diff_with_previous.removed_count} 项 ({formatBytes(volDetail.diff_with_previous.removed_bytes)})
                                      </div>
                                    </div>
                                  </div>

                                  {(volDetail.diff_with_previous.anomalies || []).length > 0 && (
                                    <div className="rounded-[12px] border border-[#d70015]/20 bg-[#fdecee] p-3.5 text-[12.5px] text-[#b42318]">
                                      <div className="font-semibold">异常增长告警</div>
                                      <ul className="mt-1 space-y-1">
                                        {volDetail.diff_with_previous.anomalies.map((an: any) => (
                                          <li key={an.dir_name}>• {an.reason}</li>
                                        ))}
                                      </ul>
                                    </div>
                                  )}

                                  <div className="rounded-[12px] border border-black/[0.06] bg-white p-4">
                                    <div className="mb-2 text-[13px] font-semibold text-[#1d1d1f]">新增/膨胀文件明细</div>
                                    <div className="max-h-52 divide-y divide-black/[0.05] overflow-auto">
                                      {(volDetail.diff_with_previous.top_added_files || []).map((af: any) => (
                                        <div key={af.rel_path} className="flex justify-between py-2 text-[12px]">
                                          <span className="truncate font-mono text-[#3c4654]">{af.rel_path}</span>
                                          <span className="font-mono font-medium text-[#b26b00] tabular-nums">
                                            +{formatBytes(af.size_bytes)}
                                          </span>
                                        </div>
                                      ))}
                                    </div>
                                  </div>
                                </div>
                              )}
                            </div>
                          ),
                        },
                        {
                          id: 2,
                          label: '大小文件筛选与单独确认',
                          content: (
                            <div className="apple-card space-y-4 rounded-[16px] p-5 text-[13px]">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex flex-wrap items-center gap-3 text-[12.5px]">
                                  <label className="flex items-center gap-1.5 text-[#515864]">
                                    最小体积 (KB)
                                    <input
                                      type="number"
                                      min={0}
                                      value={minSizeFilterKB}
                                      onChange={(e) => setMinSizeFilterKB(e.target.value)}
                                      className="w-24 rounded-[8px] border border-black/[0.1] bg-white px-2.5 py-1 text-[#1d1d1f]"
                                    />
                                  </label>
                                  <label className="flex items-center gap-1.5 text-[#515864]">
                                    软件归属
                                    <select
                                      value={ownerFilter}
                                      onChange={(e) => setOwnerFilter(e.target.value)}
                                      className="rounded-[8px] border border-black/[0.1] bg-white px-2.5 py-1 text-[#1d1d1f]"
                                    >
                                      <option value="">全部归属</option>
                                      {(volDetail.latest_snapshot.app_rank || []).map((a: any) => (
                                        <option key={a.app_owner} value={a.app_owner}>
                                          {a.app_owner}
                                        </option>
                                      ))}
                                    </select>
                                  </label>
                                </div>

                                {selectedManualFiles.length > 0 && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setDangerModal({
                                        kind: 'manual_cleanup',
                                        title: '人工单独确认：备份并清理所选文件',
                                        scopeSummary: `目标卷：${currentVol?.drive_letter} ${currentVol?.label} · 已人工勾选 ${selectedManualFiles.length} 个非保护文件`,
                                        consequenceSummary:
                                          '系统不会仅因文件大或旧而自动删除。确认后将先创建可验证的压缩备份并比对 SHA-256，再移除所选原件；若备份异常或源文件改变则保留全部原件。',
                                        payload: {
                                          volume_id: currentVol.volume_id,
                                          mode: 'manual_confirmed_items',
                                          file_paths: selectedManualFiles,
                                          explicit_user_confirm: true,
                                          archive_format: archiveFormat,
                                          compression_level: compressionLevel,
                                          password: archivePassword || undefined,
                                          retention_days: retentionDays,
                                        },
                                      })
                                    }
                                    className="inline-flex items-center gap-1.5 rounded-[9px] bg-[#d70015] px-3.5 py-1.5 text-[12.5px] font-medium text-white hover:bg-[#b80012]"
                                  >
                                    <Trash2 className="h-3.5 w-3.5" />
                                    人工确认备份并清理 ({selectedManualFiles.length} 项)
                                  </button>
                                )}
                              </div>

                              <div className="max-h-[420px] overflow-auto rounded-[12px] border border-black/[0.07] bg-white">
                                <table className="w-full text-left text-[12.5px]">
                                  <thead className="sticky top-0 border-b border-black/[0.06] bg-[#f5f7fa] text-[#6e7781]">
                                    <tr>
                                      <th className="p-3 font-medium">选择</th>
                                      <th className="p-3 font-medium">相对路径</th>
                                      <th className="p-3 font-medium">归属</th>
                                      <th className="p-3 font-medium">安全分级</th>
                                      <th className="p-3 text-right font-medium">大小</th>
                                    </tr>
                                  </thead>
                                  <tbody className="divide-y divide-black/[0.05]">
                                    {(volDetail.filtered_files || []).map((f: any) => {
                                      const isProt = f.safety_class === 'protected'
                                      const checked = selectedManualFiles.includes(f.abs_path)
                                      return (
                                        <tr key={f.id} className="hover:bg-[#f5f8fc]">
                                          <td className="p-3">
                                            <input
                                              type="checkbox"
                                              disabled={isProt}
                                              checked={checked}
                                              onChange={(e) => {
                                                if (e.target.checked) setSelectedManualFiles([...selectedManualFiles, f.abs_path])
                                                else setSelectedManualFiles(selectedManualFiles.filter((p) => p !== f.abs_path))
                                              }}
                                              className="accent-[#0071e3]"
                                            />
                                          </td>
                                          <td className="max-w-[360px] truncate p-3 font-mono text-[11.5px] text-[#3c4654]" title={f.abs_path}>
                                            {f.rel_path}
                                          </td>
                                          <td className="p-3 text-[#515864]">{f.app_owner}</td>
                                          <td className="p-3">
                                            {isProt ? (
                                              <span className="rounded-full bg-[#e7f7ee] px-2 py-0.5 text-[11px] font-medium text-[#1b8a4b]">
                                                保护名单排除
                                              </span>
                                            ) : f.safety_class === 'whitelist_regenerable' ? (
                                              <span className="rounded-full bg-[#e8f2fd] px-2 py-0.5 text-[11px] font-medium text-[#0071e3]">
                                                可再生白名单
                                              </span>
                                            ) : (
                                              <span className="rounded-full bg-[#fef4e5] px-2 py-0.5 text-[11px] font-medium text-[#b26b00]">
                                                需单独确认
                                              </span>
                                            )}
                                          </td>
                                          <td className="p-3 text-right font-mono text-[#1d1d1f] tabular-nums">
                                            {formatBytes(f.size_bytes)}
                                          </td>
                                        </tr>
                                      )
                                    })}
                                  </tbody>
                                </table>
                              </div>
                            </div>
                          ),
                        },
                      ]}
                    />
                  )}
                </div>,

                /* ==================== TAB 2: 跨盘精确内容查重 ==================== */
                <div key="tab-duplicates" className="space-y-4">
                  <div className="apple-card rounded-[16px] p-5">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div>
                        <h2 className="text-[16px] font-semibold text-[#1d1d1f]">
                          跨盘精确查重（全文件 SHA-256 + NTFS 硬链接识别）
                        </h2>
                        <p className="mt-0.5 text-[12.5px] text-[#6e7781]">
                          绝不仅凭同名或同大小删除；自动识别同卷硬链接共享数据块，不虚报双倍释放空间。
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={runDuplicateFinder}
                        className="inline-flex items-center gap-1.5 rounded-[10px] bg-[#0071e3] px-4 py-2 text-[13px] font-medium text-white shadow-[0_2px_8px_rgba(0,113,227,0.25)] hover:bg-[#005ec0]"
                      >
                        <Copy className="h-3.5 w-3.5" />
                        开始跨卷 SHA-256 查重
                      </button>
                    </div>

                    <div className="mt-4 flex flex-wrap gap-2 text-[12.5px]">
                      {(overview?.volumes || []).map((v: any) => {
                        const checked = dupVolIds.includes(v.volume_id)
                        return (
                          <label
                            key={v.volume_id}
                            className={cn(
                              'inline-flex cursor-pointer items-center gap-1.5 rounded-full border px-3 py-1 transition-colors',
                              checked
                                ? 'border-[#0071e3]/35 bg-[#e8f2fd] font-medium text-[#0071e3]'
                                : 'border-black/[0.08] bg-white text-[#515864]'
                            )}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={(e) => {
                                if (e.target.checked) setDupVolIds([...dupVolIds, v.volume_id])
                                else setDupVolIds(dupVolIds.filter((id) => id !== v.volume_id))
                              }}
                              className="accent-[#0071e3]"
                            />
                            {v.drive_letter} {v.label}
                          </label>
                        )
                      })}
                    </div>
                  </div>

                  {dupResult && (
                    <div className="space-y-3">
                      <div className="apple-card flex flex-wrap items-center justify-between gap-2 rounded-[14px] px-4 py-3 text-[13px]">
                        <span className="text-[#3c4654]">
                          命中 <strong>{dupResult.group_count}</strong> 组内容完全一致簇 · 识别同卷硬链接{' '}
                          <strong>{dupResult.hardlink_siblings_detected}</strong> 项 · 预计净可释放{' '}
                          <strong className="text-[#1b8a4b]">{formatBytes(dupResult.total_reclaimable_bytes)}</strong>
                        </span>

                        {selectedDupFiles.length > 0 && (
                          <button
                            type="button"
                            onClick={() => {
                              const targetVol = selectedDupFiles[0].volume_id
                              const pathsOnVol = selectedDupFiles.filter((x) => x.volume_id === targetVol).map((x) => x.abs_path)
                              setDangerModal({
                                kind: 'manual_cleanup',
                                title: '人工单独确认：备份并清理勾选的重复副本',
                                scopeSummary: `卷 ${targetVol} 上的 ${pathsOnVol.length} 个重复副本（基准原件已锁定保留）`,
                                consequenceSummary:
                                  '将在删除前生成可验证的压缩备份包并复核源文件 SHA-256 未发生改变，随后清理冗余副本。',
                                payload: {
                                  volume_id: targetVol,
                                  mode: 'manual_confirmed_items',
                                  file_paths: pathsOnVol,
                                  explicit_user_confirm: true,
                                  archive_format: archiveFormat,
                                },
                              })
                            }}
                            className="rounded-[9px] bg-[#d70015] px-3 py-1.5 text-[12px] font-medium text-white hover:bg-[#b80012]"
                          >
                            备份并清理所选副本 ({selectedDupFiles.length} 项)
                          </button>
                        )}
                      </div>

                      {(dupResult.groups || []).map((g: any) => (
                        <div key={g.sha256} className="apple-card rounded-[16px] p-4 text-[12.5px]">
                          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-black/[0.06] pb-3">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-mono font-medium text-[#1d1d1f]">SHA-256 {g.sha256.slice(0, 18)}…</span>
                              {g.cross_volume && (
                                <span className="rounded-full bg-[#e8f2fd] px-2.5 py-0.5 text-[11px] font-medium text-[#0071e3]">
                                  跨盘重复
                                </span>
                              )}
                              {g.only_hardlinks && (
                                <span className="rounded-full bg-[#fef4e5] px-2.5 py-0.5 text-[11px] font-medium text-[#b26b00]">
                                  仅硬链接镜像（删除不释放空间）
                                </span>
                              )}
                            </div>
                            <div className="text-[#515864] tabular-nums">
                              单文件 {formatBytes(g.size_bytes)} · 物理独立副本 {g.distinct_physical_copies} 份 · 可释放{' '}
                              <strong className="text-[#1b8a4b]">{formatBytes(g.reclaimable_bytes)}</strong>
                            </div>
                          </div>

                          <div className="mt-2.5 space-y-1.5">
                            {g.members.map((m: any, idx: number) => {
                              const isChecked = selectedDupFiles.some((x) => x.abs_path === m.abs_path)
                              const disabled = idx === 0 || m.is_hardlink_sibling || m.safety_class === 'protected'
                              return (
                                <div
                                  key={m.abs_path}
                                  className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] bg-[#f5f7fa] px-3 py-2"
                                >
                                  <label className="flex items-center gap-2">
                                    <input
                                      type="checkbox"
                                      disabled={disabled}
                                      checked={isChecked}
                                      onChange={(e) => {
                                        if (e.target.checked)
                                          setSelectedDupFiles([...selectedDupFiles, { volume_id: m.volume_id, abs_path: m.abs_path }])
                                        else setSelectedDupFiles(selectedDupFiles.filter((x) => x.abs_path !== m.abs_path))
                                      }}
                                      className="accent-[#0071e3]"
                                    />
                                    <span className="rounded bg-white px-2 py-0.5 text-[11px] text-[#515864] shadow-[0_1px_1px_rgba(0,0,0,0.04)]">
                                      {m.volume_display}
                                    </span>
                                    <code className="text-[12px] text-[#1d1d1f]">{m.rel_path}</code>
                                  </label>
                                  <div className="flex items-center gap-2 text-[11px]">
                                    {idx === 0 && (
                                      <span className="rounded-full bg-[#e7f7ee] px-2 py-0.5 font-medium text-[#1b8a4b]">
                                        保留基准件
                                      </span>
                                    )}
                                    {m.is_hardlink_sibling && (
                                      <span className="rounded-full bg-[#fef4e5] px-2 py-0.5 font-medium text-[#b26b00]">
                                        NTFS 硬链接 (inode={m.inode})
                                      </span>
                                    )}
                                  </div>
                                </div>
                              )
                            })}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>,

                /* ==================== TAB 3: 可解释建议、三级授权与保护名单 ==================== */
                <div key="tab-cleanup" className="space-y-5">
                  <div className="apple-card rounded-[16px] p-5">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div>
                        <h2 className="text-[16px] font-semibold text-[#1d1d1f]">
                          可解释清理建议与三级安全授权 · {currentVol ? `${currentVol.drive_letter} ${currentVol.label}` : ''}
                        </h2>
                        <p className="mt-0.5 text-[12.5px] text-[#6e7781]">
                          顺序保护：① 开通本卷写授权 → ② 展开预览具体文件明细 → ③ 显式授权该规则 → ④ 压缩备份校验通过后清理。
                        </p>
                      </div>
                      {currentVol?.is_virtual_test && (
                        <button
                          type="button"
                          onClick={() => toggleVolumeAuth(currentVol)}
                          className={cn(
                            'inline-flex items-center gap-1.5 rounded-[10px] px-4 py-2 text-[13px] font-medium transition-colors',
                            currentVol.write_authorized
                              ? 'border border-[#1b8a4b]/25 bg-[#e7f7ee] text-[#146c3a]'
                              : 'bg-[#0071e3] text-white shadow-[0_2px_8px_rgba(0,113,227,0.25)] hover:bg-[#005ec0]'
                          )}
                        >
                          {currentVol.write_authorized ? <Unlock className="h-4 w-4" /> : <Lock className="h-4 w-4" />}
                          {currentVol.write_authorized ? '当前卷已授权写操作 (点击撤回只读)' : '第 1 步：点击开通当前隔离卷授权'}
                        </button>
                      )}
                    </div>

                    {volDetail?.backup_recommendation && (
                      <div className="mt-4 rounded-[12px] border border-black/[0.06] bg-[#f5f7fa] p-3.5 text-[12.5px]">
                        <div className="mb-2.5 text-[#3c4654]">{volDetail.backup_recommendation.reason}</div>
                        <div className="flex flex-wrap items-center gap-3 text-[#515864]">
                          <label className="flex items-center gap-1.5">
                            备份格式
                            <select
                              value={archiveFormat}
                              onChange={(e) => setArchiveFormat(e.target.value as 'zip' | '7z')}
                              className="rounded-[8px] border border-black/[0.1] bg-white px-2.5 py-1 text-[#1d1d1f]"
                            >
                              <option value="zip">ZIP (系统资源管理器直解)</option>
                              <option value="7z">7z (高压缩率 / 7-Zip)</option>
                            </select>
                          </label>
                          <label className="flex items-center gap-1.5">
                            压缩级别
                            <input
                              type="number"
                              min={0}
                              max={9}
                              value={compressionLevel}
                              onChange={(e) => setCompressionLevel(Number(e.target.value))}
                              className="w-14 rounded-[8px] border border-black/[0.1] bg-white px-2 py-1 text-[#1d1d1f]"
                            />
                          </label>
                          <label className="flex items-center gap-1.5">
                            加密密码
                            <input
                              type="password"
                              value={archivePassword}
                              onChange={(e) => setArchivePassword(e.target.value)}
                              placeholder="留空不加密"
                              className="w-28 rounded-[8px] border border-black/[0.1] bg-white px-2.5 py-1 text-[#1d1d1f]"
                            />
                          </label>
                          <label className="flex items-center gap-1.5">
                            保留天数
                            <input
                              type="number"
                              min={1}
                              max={365}
                              value={retentionDays}
                              onChange={(e) => setRetentionDays(Number(e.target.value))}
                              className="w-16 rounded-[8px] border border-black/[0.1] bg-white px-2 py-1 text-[#1d1d1f]"
                            />
                          </label>
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Motion Primitives Accordion 苹果化白名单规则列表 */}
                  <Accordion className="space-y-3">
                    {(volDetail?.recommendations || []).map((rec: any) => (
                      <AccordionItem key={rec.rule_id} value={rec.rule_id} className="apple-card rounded-[16px] p-5">
                        <div className="flex flex-wrap items-start justify-between gap-4">
                          <div className="flex-1 space-y-1.5">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-[15px] font-semibold text-[#1d1d1f]">{rec.title}</span>
                              <span className="rounded-full bg-[#e8f2fd] px-2.5 py-0.5 text-[11px] font-medium text-[#0071e3]">
                                建议{rec.recommended_cadence_label}
                              </span>
                              <span className="rounded-full bg-black/[0.05] px-2.5 py-0.5 text-[11px] text-[#515864]">
                                存留 ≥ {rec.policy.min_age_days} 天
                              </span>
                              <span
                                className={cn(
                                  'rounded-full px-2.5 py-0.5 text-[11px] font-medium',
                                  rec.policy.previewed ? 'bg-[#e7f7ee] text-[#1b8a4b]' : 'bg-[#fef4e5] text-[#b26b00]'
                                )}
                              >
                                {rec.policy.previewed ? '已预览' : '待预览'}
                              </span>
                            </div>
                            <p className="text-[13px] text-[#3c4654]">{rec.reason}</p>
                            <p className="text-[12px] text-[#6e7781]">
                              影响：{rec.impact} · 历史：{rec.past_effect}
                            </p>
                          </div>

                          <div className="flex flex-col items-end gap-2.5">
                            <div className="text-right">
                              <div className="text-[19px] font-semibold text-[#1d1d1f] tabular-nums">
                                {formatBytes(rec.reclaim_bytes)}
                              </div>
                              <div className="text-[11.5px] text-[#86868b]">{rec.eligible_count} 个可回收文件</div>
                            </div>

                            <div className="flex flex-wrap items-center gap-2 text-[12px]">
                              <AccordionTrigger className="inline-flex items-center gap-1 rounded-[8px] border border-black/[0.09] bg-white px-2.5 py-1.5 font-medium text-[#3c4654] hover:bg-[#f5f7fa]">
                                <Eye className="h-3.5 w-3.5 text-[#0071e3]" />
                                预览与调整
                              </AccordionTrigger>

                              {!rec.policy.previewed ? (
                                <button
                                  type="button"
                                  onClick={() => updateRulePolicy(rec.rule_id, { mark_previewed: true })}
                                  className="rounded-[8px] border border-[#0071e3]/30 bg-[#e8f2fd] px-2.5 py-1.5 font-medium text-[#0071e3] hover:bg-[#d8e9fc]"
                                >
                                  确认已预览
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  onClick={() => updateRulePolicy(rec.rule_id, { authorized: !rec.policy.authorized })}
                                  className={cn(
                                    'rounded-[8px] border px-2.5 py-1.5 font-medium',
                                    rec.policy.authorized
                                      ? 'border-[#1b8a4b]/25 bg-[#e7f7ee] text-[#146c3a]'
                                      : 'border-[#b26b00]/25 bg-[#fef4e5] text-[#8a5200]'
                                  )}
                                >
                                  {rec.policy.authorized ? '规则已授权 (点击停用)' : '开通本规则授权'}
                                </button>
                              )}

                              <button
                                type="button"
                                disabled={!rec.can_execute_now}
                                onClick={() =>
                                  setDangerModal({
                                    kind: 'rule_cleanup',
                                    title: `备份并清理：${rec.title}`,
                                    scopeSummary: `目标卷：${currentVol?.drive_letter} ${currentVol?.label} · 命中 ${rec.eligible_count} 个白名单缓存文件 · 预计释放 ${formatBytes(rec.reclaim_bytes)}`,
                                    consequenceSummary: `将先打包为 ${archiveFormat.toUpperCase()} 归档${archivePassword ? '(AES-256加密)' : ''}至 [${overview?.backup_target_dir}]，逐文件验证 SHA-256 一致且复核源文件未变动后，再执行删除。任何空间不足、归档损坏或源文件变化均会自动中止并保留全部原件。`,
                                    payload: {
                                      volume_id: currentVol.volume_id,
                                      mode: 'whitelist_rule',
                                      rule_id: rec.rule_id,
                                      archive_format: archiveFormat,
                                      compression_level: compressionLevel,
                                      password: archivePassword || undefined,
                                      retention_days: retentionDays,
                                    },
                                  })
                                }
                                className="rounded-[8px] bg-[#0071e3] px-3 py-1.5 font-medium text-white hover:bg-[#005ec0] disabled:cursor-not-allowed disabled:bg-black/[0.08] disabled:text-[#86868b]"
                              >
                                先备份再清理
                              </button>
                            </div>
                          </div>
                        </div>

                        <AccordionContent className="mt-4 border-t border-black/[0.06] pt-3.5 text-[12.5px]">
                          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-1.5 text-[#515864]">
                              <span>最低存留天数：</span>
                              {[0, 3, 7, 14, 30].map((d) => (
                                <button
                                  key={d}
                                  type="button"
                                  onClick={() => updateRulePolicy(rec.rule_id, { min_age_days: d, mark_previewed: true })}
                                  className={cn(
                                    'rounded-[7px] px-2.5 py-1 text-[12px] font-medium',
                                    rec.policy.min_age_days === d
                                      ? 'bg-[#0071e3] text-white'
                                      : 'bg-black/[0.05] text-[#515864] hover:bg-black/[0.09]'
                                  )}
                                >
                                  ≥{d}天
                                </button>
                              ))}
                            </div>
                          </div>

                          <div className="max-h-48 overflow-auto rounded-[10px] border border-black/[0.06] bg-[#f5f7fa] p-3">
                            {(rec.sample_files || []).length === 0 ? (
                              <p className="text-[#86868b]">当前阈值下无待处理文件。</p>
                            ) : (
                              <div className="divide-y divide-black/[0.05]">
                                {rec.sample_files.map((sf: any) => (
                                  <div key={sf.abs_path} className="flex items-center justify-between gap-2 py-1.5 text-[11.5px]">
                                    <code className="truncate text-[#3c4654]">{sf.abs_path}</code>
                                    <div className="flex shrink-0 items-center gap-3 tabular-nums">
                                      <span className="text-[#86868b]">存留 {sf.age_days} 天</span>
                                      <span className="font-mono font-medium text-[#1d1d1f]">{formatBytes(sf.size_bytes)}</span>
                                      <button
                                        type="button"
                                        onClick={() =>
                                          updateRulePolicy(rec.rule_id, {
                                            excluded_paths: [...(rec.policy.excluded_paths || []), sf.abs_path],
                                          })
                                        }
                                        className="font-medium text-[#b26b00] hover:underline"
                                      >
                                        排除此项
                                      </button>
                                    </div>
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        </AccordionContent>
                      </AccordionItem>
                    ))}
                  </Accordion>

                  {/* 保护红线名单管理 */}
                  <div className="apple-card rounded-[16px] p-5 text-[12.5px]">
                    <h3 className="flex items-center gap-2 text-[14.5px] font-semibold text-[#1d1d1f]">
                      <ShieldCheck className="h-4 w-4 text-[#1b8a4b]" />
                      默认保护红线与自定义排除名单
                    </h3>
                    <p className="mt-0.5 text-[12px] text-[#6e7781]">
                      系统关键文件、密码私钥、浏览器 Cookie 与登录会话、游戏存档、办公文档、微信/QQ 聊天附件、相机照片与备份目录默认永久排除。
                    </p>
                    <div className="mt-3 flex flex-wrap gap-2">
                      <input
                        type="text"
                        value={newProtectedPattern}
                        onChange={(e) => setNewProtectedPattern(e.target.value)}
                        placeholder="新增保护目录或通配规则，如 */design_assets/* 或 *.psd"
                        className="min-w-[260px] flex-1 rounded-[9px] border border-black/[0.1] bg-white px-3 py-1.5"
                      />
                      <input
                        type="text"
                        value={newProtectedReason}
                        onChange={(e) => setNewProtectedReason(e.target.value)}
                        placeholder="保护原因"
                        className="w-48 rounded-[9px] border border-black/[0.1] bg-white px-3 py-1.5"
                      />
                      <button
                        type="button"
                        onClick={async () => {
                          if (!newProtectedPattern.trim()) return
                          try {
                            await apiPost('/api/protection/paths', {
                              path_pattern: newProtectedPattern.trim(),
                              reason: newProtectedReason,
                            })
                            setNewProtectedPattern('')
                            notify('ok', '已加入保护名单，任何自动或手动清理均会强制排除匹配项')
                            refreshAll()
                          } catch (err: any) {
                            notify('err', err.message)
                          }
                        }}
                        className="rounded-[9px] border border-[#1b8a4b]/25 bg-[#e7f7ee] px-3.5 py-1.5 font-medium text-[#146c3a] hover:bg-[#d7f1e2]"
                      >
                        添加保护规则
                      </button>
                    </div>

                    <div className="mt-3 flex max-h-36 flex-wrap gap-1.5 overflow-auto">
                      {(protection?.protected_paths || []).map((pp: any) => (
                        <span
                          key={pp.id}
                          className="inline-flex items-center gap-1.5 rounded-full border border-black/[0.07] bg-white px-2.5 py-1 text-[11px]"
                          title={pp.reason}
                        >
                          <code className="font-medium text-[#146c3a]">{pp.path_pattern}</code>
                          <span className="text-[#86868b]">{pp.reason}</span>
                          {!pp.is_builtin && (
                            <button
                              type="button"
                              onClick={async () => {
                                await apiDelete(`/api/protection/paths/${pp.id}`)
                                refreshAll()
                              }}
                              className="text-[#d70015]"
                            >
                              ×
                            </button>
                          )}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>,

                /* ==================== TAB 4: 日 / 周 / 月计划与运行审计日志 ==================== */
                <div key="tab-schedules" className="space-y-5">
                  <div className="apple-card rounded-[16px] p-5 text-[13px]">
                    <h2 className="text-[16px] font-semibold text-[#1d1d1f]">日 / 周 / 月独立自动清理与定时备份</h2>
                    <p className="mt-0.5 text-[12.5px] text-[#6e7781]">
                      仅限隔离卷。清理需预览并授权，关闭应用后停止检查。重启后需重新开启。
                    </p>
                    <label className="mt-3 flex items-center gap-2">
                      <input type="checkbox" checked={autoCheck} onChange={e => setAutoCheck(e.target.checked)} />
                      本次打开期间自动执行所有已启用的到期计划（立即检查，之后每 30 秒检查一次）
                    </label>
                    <p className="mt-3 text-xs text-[#515864]">
                      {schedKind === 'cleanup' ? '选择清理规则（先扫描当前卷，再到清理建议中授权）' : '备份范围（每行一个完整路径，留空备份整个隔离卷，跳过备份目录）'}
                    </p>
                    {schedKind === 'cleanup' ? (
                      <div className="mt-2 flex flex-wrap gap-3">
                        {(volDetail?.recommendations || []).filter((r: any) => r.volume_id === selectedVolId && r.whitelist_regenerable).map((r: any) => (
                          <label key={r.rule_id}>
                            <input type="checkbox" checked={schedRuleIds.includes(r.rule_id)}
                              onChange={e => setSchedRuleIds(e.target.checked ? [...schedRuleIds, r.rule_id] : schedRuleIds.filter(id => id !== r.rule_id))} />
                            {' '}{r.title}
                          </label>
                        ))}
                      </div>
                    ) : <textarea className="mt-2 w-full rounded border p-2" aria-label="备份范围" value={schedSources} onChange={e => setSchedSources(e.target.value)} />}
                    <p className="mt-2">
                      {schedCadence === 'weekly' && <label>每周 <select value={schedWeekday} onChange={e => setSchedWeekday(Number(e.target.value))}>
                        {Array.from('一二三四五六日').map((day,i) => <option key={day} value={i}>星期{day}</option>)}
                      </select></label>}
                      {schedCadence === 'monthly' && <label>每月 <select value={schedMonthday} onChange={e => setSchedMonthday(Number(e.target.value))}>
                        {Array.from({length:28},(_,i) => <option key={i} value={i+1}>{i+1} 日</option>)}
                      </select></label>}
                    </p>

                    <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                      <label className="flex flex-col gap-1 text-[12px] text-[#515864]">
                        任务类型
                        <select
                          value={schedKind}
                          onChange={(e) => setSchedKind(e.target.value as 'cleanup' | 'backup')}
                          className="rounded-[9px] border border-black/[0.1] bg-white px-3 py-2 text-[13px] text-[#1d1d1f]"
                        >
                          <option value="cleanup">自动白名单清理 (含前置备份)</option>
                          <option value="backup">独立定期压缩备份</option>
                        </select>
                      </label>

                      <label className="flex flex-col gap-1 text-[12px] text-[#515864]">
                        执行频率
                        <select
                          value={schedCadence}
                          onChange={(e) => setSchedCadence(e.target.value as any)}
                          className="rounded-[9px] border border-black/[0.1] bg-white px-3 py-2 text-[13px] text-[#1d1d1f]"
                        >
                          <option value="daily">每日 (Daily)</option>
                          <option value="weekly">每周 (Weekly)</option>
                          <option value="monthly">每月 (Monthly)</option>
                        </select>
                      </label>

                      <label className="flex flex-col gap-1 text-[12px] text-[#515864]">
                        计划时间 (HH:MM)
                        <input
                          type="time"
                          value={schedTime}
                          onChange={(e) => setSchedTime(e.target.value)}
                          className="rounded-[9px] border border-black/[0.1] bg-white px-3 py-2 text-[13px] text-[#1d1d1f]"
                        />
                      </label>

                      <label className="flex flex-col gap-1 text-[12px] text-[#515864]">
                        错过计划处理
                        <select
                          value={schedMissedPolicy}
                          onChange={(e) => setSchedMissedPolicy(e.target.value as any)}
                          className="rounded-[9px] border border-black/[0.1] bg-white px-3 py-2 text-[13px] text-[#1d1d1f]"
                        >
                          <option value="run_on_next_check">下次空闲时补跑</option>
                          <option value="skip_to_next">顺延下一周期</option>
                          <option value="notify_only">仅记录提醒</option>
                        </select>
                      </label>
                    </div>

                    <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-black/[0.06] pt-4 text-[12.5px]">
                      <div className="flex flex-wrap items-center gap-4 text-[#515864]">
                        <label className="flex items-center gap-1.5">
                          最小阈值 (KB)
                          <input
                            type="number"
                            value={schedMinKB}
                            onChange={(e) => setSchedMinKB(Number(e.target.value))}
                            className="w-20 rounded-[8px] border border-black/[0.1] bg-white px-2 py-1 text-[#1d1d1f]"
                          />
                        </label>
                        <label className="flex items-center gap-1.5">
                          闲置 (秒)
                          <input
                            type="number"
                            value={schedIdleSec}
                            onChange={(e) => setSchedIdleSec(Number(e.target.value))}
                            className="w-16 rounded-[8px] border border-black/[0.1] bg-white px-2 py-1 text-[#1d1d1f]"
                          />
                        </label>
                        <label className="flex items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={schedPauseBattery}
                            onChange={(e) => setSchedPauseBattery(e.target.checked)}
                            className="accent-[#0071e3]"
                          />
                          电池供电暂停
                        </label>
                        <label className="flex items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={schedPauseGame}
                            onChange={(e) => setSchedPauseGame(e.target.checked)}
                            className="accent-[#0071e3]"
                          />
                          游戏运行时暂停
                        </label>
                      </div>

                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={async () => {
                            if (!selectedVolId) return
                            try {
                              if (!schedTime) throw new Error('请选择计划时间')
                              if (schedKind === 'cleanup' && !schedRuleIds.length) throw new Error('请选择清理规则')
                              await apiPost('/api/schedules', {
                                volume_id: selectedVolId,
                                task_kind: schedKind,
                                cadence: schedCadence,
                                time_hhmm: schedTime,
                                weekday: schedWeekday,
                                monthday: schedMonthday,
                                source_paths: schedKind === 'backup' ? schedSources.split(/\r?\n/).map(p => p.trim()).filter(Boolean) : [],
                                rule_ids: schedKind === 'cleanup' ? schedRuleIds : [],
                                backup_format: archiveFormat,
                                min_reclaim_bytes: schedMinKB * 1024,
                                require_idle_sec: schedIdleSec,
                                pause_on_battery: schedPauseBattery,
                                pause_on_game: schedPauseGame,
                                missed_policy: schedMissedPolicy,
                              })
                              notify('ok', '已创建卷专属定时计划（进程内隔离排期，未修改系统任务计划配置）')
                              refreshAll()
                            } catch (err: any) {
                              notify('err', err.message)
                            }
                          }}
                          className="rounded-[9px] bg-[#0071e3] px-4 py-2 font-medium text-white shadow-[0_2px_6px_rgba(0,113,227,0.25)] hover:bg-[#005ec0]"
                        >
                          为当前卷保存计划
                        </button>
                        <button
                          type="button"
                          onClick={async () => {
                            const r = await apiPost('/api/schedules/run-due-check')
                            notify('ok', `已执行到期计划巡检（检查项：${r.reports?.length || 0}）`)
                            refreshAll()
                          }}
                          className="rounded-[9px] border border-black/[0.09] bg-white px-3 py-2 font-medium text-[#3c4654] hover:bg-[#f5f7fa]"
                        >
                          立即巡检到期任务
                        </button>
                      </div>
                    </div>
                  </div>

                  {schedules.length > 0 && (
                    <div className="space-y-2.5">
                      {schedules.map((s: any) => (
                        <div
                          key={s.schedule_id}
                          className="apple-card flex flex-wrap items-center justify-between gap-3 rounded-[14px] p-4 text-[12.5px]"
                        >
                          <div>
                            <div className="flex items-center gap-2 font-semibold text-[#1d1d1f]">
                              <span>
                                [{s.cadence.toUpperCase()}] {s.task_kind === 'cleanup' ? '自动清理计划' : '独立定时备份'}
                              </span>
                              <span className="rounded-full bg-[#e8f2fd] px-2 py-0.5 text-[11px] font-medium text-[#0071e3]">
                                卷 {s.volume_id}
                              </span>
                              {s.paused && (
                                <span className="rounded-full bg-[#fef4e5] px-2 py-0.5 text-[11px] font-medium text-[#b26b00]">
                                  已暂停
                                </span>
                              )}
                            </div>
                            <div className="mt-1 text-[#515864]">
                              下次预计运行：<strong className="text-[#1d1d1f]">{formatTime(s.next_run_at)}</strong> · 阈值{' '}
                              {formatBytes(s.min_reclaim_bytes)} · 闲置 {s.require_idle_sec}s · 错过策略 {s.missed_policy}
                            </div>
                            <div className="mt-0.5 text-[11.5px] text-[#6e7781]">状态：{s.last_message}</div>
                          </div>
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              onClick={async () => {
                                await apiPost(`/api/schedules/${s.schedule_id}/toggle-pause`)
                                refreshAll()
                              }}
                              className="rounded-[8px] border border-black/[0.09] bg-white px-3 py-1.5 font-medium text-[#3c4654] hover:bg-[#f5f7fa]"
                            >
                              {s.paused ? '恢复排期' : '暂停'}
                            </button>
                            <button
                              type="button"
                              onClick={async () => {
                                await apiDelete(`/api/schedules/${s.schedule_id}`)
                                refreshAll()
                              }}
                              className="rounded-[8px] border border-[#d70015]/20 bg-[#fdecee] px-3 py-1.5 font-medium text-[#d70015] hover:bg-[#fbd8dd]"
                            >
                              取消计划
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="apple-card rounded-[16px] p-5 text-[12.5px]">
                    <h3 className="mb-3 text-[15px] font-semibold text-[#1d1d1f]">运行与安全拦截审计日志</h3>
                    <div className="max-h-72 divide-y divide-black/[0.05] overflow-auto rounded-[12px] border border-black/[0.06] bg-white">
                      {(overview?.recent_logs || []).map((lg: any) => (
                        <div key={lg.log_id} className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
                          <div className="flex items-center gap-2.5">
                            <span
                              className={cn(
                                'rounded-full px-2 py-0.5 text-[10.5px] font-semibold uppercase',
                                lg.status === 'ok'
                                  ? 'bg-[#e7f7ee] text-[#1b8a4b]'
                                  : lg.status === 'aborted' || lg.status === 'error'
                                    ? 'bg-[#fdecee] text-[#d70015]'
                                    : 'bg-[#fef4e5] text-[#b26b00]'
                              )}
                            >
                              {lg.action_type} · {lg.status}
                            </span>
                            <span className="text-[#1d1d1f]">{lg.summary}</span>
                          </div>
                          <span className="font-mono text-[11px] text-[#86868b] tabular-nums">{formatTime(lg.created_at)}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>,

                /* ==================== TAB 5: 备份中心与离线无依赖还原 ==================== */
                <div key="tab-backups" className="space-y-5">
                  <div className="apple-card flex flex-wrap items-center justify-between gap-3 rounded-[16px] p-5">
                    <div>
                      <h2 className="text-[16px] font-semibold text-[#1d1d1f]">备份中心与离线无依赖恢复仓</h2>
                      <p className="mt-0.5 text-[12.5px] text-[#6e7781]">
                        备份位置 <code className="rounded bg-black/[0.05] px-1.5 py-0.5 text-[#1d1d1f]">{backupsData?.backup_target_dir}</code> · 卸载本软件后仍可直接用系统资源管理器或 7-Zip 解压还原。
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2.5 text-[12.5px]">
                      <label className="flex items-center gap-1.5 text-[#515864]">
                        <input
                          type="checkbox"
                          checked={importantLockNew}
                          onChange={(e) => setImportantLockNew(e.target.checked)}
                          className="accent-[#0071e3]"
                        />
                        锁定为重要永久备份
                      </label>
                      <button
                        type="button"
                        onClick={async () => {
                          if (!volDetail?.filtered_files?.length) {
                            notify('warn', '请先扫描当前隔离卷，再创建手动快照备份')
                            return
                          }
                          try {
                            const samplePaths = volDetail.filtered_files.slice(0, 4).map((f: any) => f.abs_path)
                            const res = await apiPost('/api/backups/manual', {
                              volume_id: selectedVolId,
                              file_paths: samplePaths,
                              archive_format: archiveFormat,
                              compression_level: compressionLevel,
                              password: archivePassword || undefined,
                              retention_days: retentionDays,
                              important_locked: importantLockNew,
                              note: '备份中心手动抽样压缩备份',
                            })
                            notify('ok', `已创建并校验手动备份 [${res.backup.backup_id}] (${res.backup.file_count} 个文件)`)
                            refreshAll()
                          } catch (err: any) {
                            notify('err', err.message)
                          }
                        }}
                        className="rounded-[9px] bg-[#0071e3] px-3.5 py-2 font-medium text-white shadow-[0_2px_6px_rgba(0,113,227,0.25)] hover:bg-[#005ec0]"
                      >
                        手动创建压缩备份
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          const r = await apiPost('/api/backups/purge-expired')
                          notify(
                            'ok',
                            `已清理到期普通备份 ${r.purged.length} 个，永久保留重要锁定备份 ${r.kept_important_locked.length} 个。`
                          )
                          refreshAll()
                        }}
                        className="rounded-[9px] border border-black/[0.09] bg-white px-3 py-2 font-medium text-[#3c4654] hover:bg-[#f5f7fa]"
                      >
                        回收已过期普通备份
                      </button>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    <div className="apple-card rounded-[16px] p-5 text-[12.5px]">
                      <h3 className="mb-3 flex items-center gap-1.5 text-[14.5px] font-semibold text-[#1d1d1f]">
                        <Lock className="h-4 w-4 text-[#b26b00]" />
                        永久保留的重要备份（不受过期清理影响）
                      </h3>
                      <div className="space-y-2.5">
                        {(backupsData?.important_locked || []).length === 0 ? (
                          <p className="text-[#86868b]">暂无锁定的重要备份，可在右侧备份卡片点击「锁定永久保留」。</p>
                        ) : (
                          backupsData.important_locked.map((b: any) => (
                            <BackupCardItem
                              key={b.backup_id}
                              b={b}
                              onBrowse={() => openBackupBrowser(b.backup_id)}
                              onVerify={async () => {
                                const vr = await apiPost('/api/backups/verify', {
                                  backup_id: b.backup_id,
                                  password: restorePassword || archivePassword || undefined,
                                })
                                notify(vr.ok ? 'ok' : 'err', vr.ok ? `二次开包校验通过：${vr.verified_files} 个文件 SHA-256 全部吻合` : vr.error)
                                refreshAll()
                              }}
                              onToggleLock={async () => {
                                await apiPost('/api/backups/lock', { backup_id: b.backup_id, important_locked: false })
                                refreshAll()
                              }}
                            />
                          ))
                        )}
                      </div>
                    </div>

                    <div className="apple-card rounded-[16px] p-5 text-[12.5px]">
                      <h3 className="mb-3 flex items-center gap-1.5 text-[14.5px] font-semibold text-[#1d1d1f]">
                        <Archive className="h-4 w-4 text-[#0071e3]" />
                        清理前自动备份与常规保留期备份
                      </h3>
                      <div className="space-y-2.5">
                        {(backupsData?.regular_cleanup_and_manual || []).length === 0 ? (
                          <p className="text-[#86868b]">暂无常规备份记录。</p>
                        ) : (
                          backupsData.regular_cleanup_and_manual.map((b: any) => (
                            <BackupCardItem
                              key={b.backup_id}
                              b={b}
                              onBrowse={() => openBackupBrowser(b.backup_id)}
                              onVerify={async () => {
                                const vr = await apiPost('/api/backups/verify', {
                                  backup_id: b.backup_id,
                                  password: restorePassword || archivePassword || undefined,
                                })
                                notify(vr.ok ? 'ok' : 'err', vr.ok ? `二次开包校验通过：${vr.verified_files} 个文件 SHA-256 全部吻合` : vr.error)
                                refreshAll()
                              }}
                              onToggleLock={async () => {
                                await apiPost('/api/backups/lock', { backup_id: b.backup_id, important_locked: true })
                                refreshAll()
                              }}
                            />
                          ))
                        )}
                      </div>
                    </div>
                  </div>

                  {browsingBackup && (
                    <div className="apple-card rounded-[16px] border-[#0071e3]/25 p-5 text-[12.5px]">
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-black/[0.06] pb-3">
                        <div>
                          <h3 className="text-[15px] font-semibold text-[#1d1d1f]">
                            浏览归档清单与还原：{browsingBackup.backup.backup_id} ({browsingBackup.backup.archive_format.toUpperCase()})
                          </h3>
                          <p className="mt-0.5 text-[12px] text-[#6e7781]">{browsingBackup.manifest?.offline_restore_guide}</p>
                        </div>
                        <button
                          type="button"
                          onClick={() => setBrowsingBackup(null)}
                          className="text-[12px] font-medium text-[#6e7781] hover:text-[#1d1d1f]"
                        >
                          收起清单
                        </button>
                      </div>

                      <div className="mt-3.5 flex flex-wrap items-center gap-2.5">
                        <input
                          type="text"
                          value={restoreTargetDir}
                          onChange={(e) => setRestoreTargetDir(e.target.value)}
                          placeholder="在线隔离卷内的目录（留空恢复到原位置）"
                          className="min-w-[280px] flex-1 rounded-[9px] border border-black/[0.1] bg-white px-3 py-1.5"
                        />
                        <select
                          value={restoreConflict}
                          onChange={(e) => setRestoreConflict(e.target.value as any)}
                          className="rounded-[9px] border border-black/[0.1] bg-white px-2.5 py-1.5"
                        >
                          <option value="skip">同名冲突：默认跳过不覆盖 (推荐)</option>
                          <option value="rename">同名冲突：自动改名保留双份</option>
                          <option value="overwrite">同名冲突：显式覆盖同名文件</option>
                        </select>
                        {browsingBackup.backup.encrypted && (
                          <input
                            type="password"
                            value={restorePassword}
                            onChange={(e) => setRestorePassword(e.target.value)}
                            placeholder="输入归档解密密码"
                            className="w-40 rounded-[9px] border border-[#b26b00]/35 bg-white px-2.5 py-1.5"
                          />
                        )}
                        <button
                          type="button"
                          disabled={selectedRestoreArcs.length === 0}
                          onClick={() =>
                            setDangerModal({
                              kind: 'restore',
                              title: `从备份 [${browsingBackup.backup.backup_id}] 恢复文件`,
                              scopeSummary: `已选 ${selectedRestoreArcs.length} / ${browsingBackup.manifest?.files?.length || 0} 个文件 · 目标：${restoreTargetDir.trim() || '原卷原始目录 (自动核验 Volume GUID)'}`,
                              consequenceSummary: `同名策略：${restoreConflict === 'skip' ? '默认不覆盖任何已有同名文件' : restoreConflict === 'rename' ? '自动添加后缀保留双份' : '覆盖同名目标文件'}；自动拦截任何 ../ 路径越界，落盘后再次校验 SHA-256。`,
                              payload: {
                                backup_id: browsingBackup.backup.backup_id,
                                selected_arcnames: selectedRestoreArcs,
                                custom_target_dir: restoreTargetDir.trim() || undefined,
                                conflict_policy: restoreConflict,
                                password: restorePassword || undefined,
                              },
                            })
                          }
                          className="inline-flex items-center gap-1.5 rounded-[9px] bg-[#1b8a4b] px-3.5 py-1.5 font-medium text-white hover:bg-[#146c3a] disabled:opacity-40"
                        >
                          <RotateCcw className="h-3.5 w-3.5" />
                          执行验证还原 ({selectedRestoreArcs.length} 项)
                        </button>
                      </div>

                      <div className="mt-3 max-h-56 divide-y divide-black/[0.05] overflow-auto rounded-[10px] border border-black/[0.06] bg-white px-3">
                        {(browsingBackup.manifest?.files || []).map((mf: any) => {
                          const checked = selectedRestoreArcs.includes(mf.arcname)
                          return (
                            <label key={mf.arcname} className="flex items-center justify-between gap-2 py-2 text-[11.5px]">
                              <span className="flex items-center gap-2 truncate">
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={(e) => {
                                    if (e.target.checked) setSelectedRestoreArcs([...selectedRestoreArcs, mf.arcname])
                                    else setSelectedRestoreArcs(selectedRestoreArcs.filter((a) => a !== mf.arcname))
                                  }}
                                  className="accent-[#0071e3]"
                                />
                                <code className="truncate text-[#1d1d1f]">{mf.orig_abs_path}</code>
                              </span>
                              <span className="shrink-0 font-mono text-[#6e7781] tabular-nums">
                                {formatBytes(mf.size_bytes)} · SHA256:{mf.sha256.slice(0, 10)}…
                              </span>
                            </label>
                          )
                        })}
                      </div>
                    </div>
                  )}
                </div>,
              ]}
            </TransitionPanel>
          </main>

          {/* 极简底部开源署名栏 */}
          <footer className="border-t border-black/[0.06] px-6 py-3 text-center text-[11.5px] text-[#86868b]">
            盘迹 DiskTrace V1.0 · 纯本地离线确定性引擎（无 AI / 无遥测） · 复用开源组件署名：Motion Primitives (MIT) · Cult UI (MIT) · Libraries.dev BorderBeam (MIT) · React Bits SpotlightCard (MIT+Commons Clause)
          </footer>
        </div>
      </div>

      {/* 苹果原生弹窗质感：危险动作作用范围与后果始终可见的双重确认对话框（使用 Libraries.dev BorderBeam 浅色模式极克制高亮） */}
      {dangerModal && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="danger-modal-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-[#0f1c2e]/30 p-4 backdrop-blur-md"
        >
          <BorderBeam size="md" theme="light" colorVariant="ocean" strength={0.35} active={!reduceMotion}>
            <div className="w-full max-w-[500px] rounded-[18px] border border-black/[0.08] bg-white p-6 shadow-[0_24px_60px_rgba(15,28,46,0.22)]">
              <div className="flex items-center gap-2.5 text-[#1d1d1f]">
                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[#fef4e5] text-[#b26b00]">
                  <ShieldAlert className="h-5 w-5" />
                </div>
                <h3 id="danger-modal-title" className="text-[16px] font-semibold">
                  {dangerModal.title}
                </h3>
              </div>

              <div className="mt-4 space-y-3 rounded-[12px] border border-black/[0.06] bg-[#f5f7fa] p-4 text-[12.5px]">
                <div>
                  <div className="font-semibold text-[#1d1d1f]">作用范围（始终可见）</div>
                  <p className="mt-0.5 text-[#0071e3]">{dangerModal.scopeSummary}</p>
                </div>
                <div>
                  <div className="font-semibold text-[#1d1d1f]">执行后果与安全护栏</div>
                  <p className="mt-0.5 break-all leading-relaxed text-[#515864]">{dangerModal.consequenceSummary}</p>
                </div>
              </div>

              <div className="mt-5 flex items-center justify-end gap-2.5 text-[13px]">
                <button
                  type="button"
                  onClick={() => setDangerModal(null)}
                  className="rounded-[10px] border border-black/[0.1] bg-white px-4 py-2 font-medium text-[#3c4654] hover:bg-[#f5f7fa]"
                >
                  取消并保留现状 (Esc)
                </button>
                <button
                  type="button"
                  disabled={loading}
                  onClick={executeConfirmedDangerAction}
                  className="rounded-[10px] bg-[#0071e3] px-4 py-2 font-medium text-white shadow-[0_2px_8px_rgba(0,113,227,0.3)] hover:bg-[#005ec0] disabled:opacity-50"
                >
                  {loading ? '正在校验与执行…' : '我已核对范围，确认执行'}
                </button>
              </div>
            </div>
          </BorderBeam>
        </div>
      )}
    </div>
  )
}

function BackupCardItem({
  b,
  onBrowse,
  onVerify,
  onToggleLock,
}: {
  b: any
  onBrowse: () => void
  onVerify: () => void
  onToggleLock: () => void
}) {
  return (
    <div className="rounded-[12px] border border-black/[0.07] bg-white p-3.5 shadow-[0_1px_2px_rgba(0,0,0,0.03)]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-mono font-semibold text-[#1d1d1f]">
          <span>{b.backup_id}</span>
          <span className="rounded-full bg-[#e8f2fd] px-2 py-0.5 font-sans text-[10.5px] uppercase text-[#0071e3]">
            {b.archive_format}
          </span>
          {b.encrypted && (
            <span className="rounded-full bg-[#fef4e5] px-2 py-0.5 font-sans text-[10.5px] text-[#b26b00]">AES加密</span>
          )}
          {b.due_soon && (
            <span className="rounded-full bg-[#fdecee] px-2 py-0.5 font-sans text-[10.5px] text-[#d70015]">即将到期</span>
          )}
        </div>
        <span className="text-[11.5px] font-medium text-[#1b8a4b]">已校验 ({b.verified_status})</span>
      </div>

      <div className="mt-1.5 text-[12px] text-[#515864] tabular-nums">
        来源：{b.volume_label} · {b.file_count} 项 ({formatBytes(b.source_bytes)} → {formatBytes(b.archive_bytes)})
      </div>
      {b.same_physical_disk && (
        <div className="mt-1 text-[11px] text-[#b26b00]">同物理盘存储（已从净释放空间如实扣除）</div>
      )}

      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-black/[0.05] pt-2">
        <span className="text-[11px] text-[#86868b] tabular-nums">
          {formatTime(b.created_at)}
          {b.important_locked ? ' · 永久保留' : b.expires_at ? ` · 到期 ${formatTime(b.expires_at)}` : ''}
        </span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={onVerify}
            className="rounded-[7px] border border-black/[0.09] bg-white px-2.5 py-1 text-[11.5px] font-medium text-[#3c4654] hover:bg-[#f5f7fa]"
          >
            再次校验
          </button>
          <button
            type="button"
            onClick={onToggleLock}
            className="rounded-[7px] border border-[#b26b00]/25 bg-[#fef4e5] px-2.5 py-1 text-[11.5px] font-medium text-[#8a5200] hover:bg-[#fce9cc]"
          >
            {b.important_locked ? '解除锁定' : '锁定永久保留'}
          </button>
          <button
            type="button"
            onClick={onBrowse}
            className="rounded-[7px] bg-[#0071e3] px-2.5 py-1 text-[11.5px] font-medium text-white hover:bg-[#005ec0]"
          >
            浏览与恢复
          </button>
        </div>
      </div>
    </div>
  )
}
