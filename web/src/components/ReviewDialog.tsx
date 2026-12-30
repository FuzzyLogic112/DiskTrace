import { useEffect, useRef, useState } from 'react'
import { ArrowRight, LockKeyhole } from 'lucide-react'
import { formatBytes } from '@/lib/utils'

export type ReviewRequest = {
  kind: 'rule_cleanup' | 'manual_cleanup' | 'backup' | 'restore'
  title: string
  scopeSummary: string
  consequenceSummary: string
  payload: Record<string, any>
}
export type Review = ReviewRequest & {
  preview: any
  needsVolume: boolean
  needsRule: boolean
}

export default function ReviewDialog({ review, busy, error, onClose, onGrant, onCommit }: {
  review: Review; busy: boolean; error: string; onClose: () => void
  onGrant: (what: 'volume' | 'rule') => void; onCommit: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [checked, setChecked] = useState(false)
  const [limit, setLimit] = useState(40)
  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])
  const files = review.preview.files || []
  const scopes = (review.preview.scope || []).map((p:any)=>typeof p==='string'?p:p?.path).filter(Boolean)
  const label = review.kind === 'backup' ? '创建备份' : review.kind === 'restore' ? '恢复所选文件' : '备份并清理'
  return <dialog ref={dialog} className="review-dialog" aria-labelledby="review-title" onCancel={e => { e.preventDefault(); if (!busy) onClose() }}>
    <div className="review-heading"><LockKeyhole size={19}/><span>操作核对</span></div>
    <h2 id="review-title">{review.title}</h2>
    <p>{review.scopeSummary}</p>
    <dl className="review-data">
      <dt>文件范围</dt><dd>{files.length} 项</dd>
      {review.payload.volume_id && <><dt>磁盘标识</dt><dd>{review.payload.volume_id}</dd></>}
      <dt>{review.kind === 'restore' ? '恢复到' : '备份到'}</dt><dd>{review.preview.target_dir || '原始目录（按文件清单）'}</dd>
      {review.kind === 'restore' && <><dt>同名文件</dt><dd>{review.payload.conflict_policy === 'rename' ? '保留双份，自动改名' : review.payload.conflict_policy === 'overwrite' ? '覆盖（仅隔离测试）' : '跳过，不覆盖'}</dd></>}
    </dl>
    <div className="review-files" aria-label="实际操作文件">
      {files.slice(0,limit).map((f:any,i:number) => <div key={i}><span>{typeof f === 'string' ? f : f.abs_path || f.orig_abs_path || f.target_path || f.destination || f.arcname || f.rel_path}</span>{f.size_bytes != null && <small>{formatBytes(f.size_bytes)}</small>}</div>)}
      {files.length > limit && <button type="button" onClick={()=>setLimit(n=>n+100)}>再看 100 项（余 {files.length-limit} 项）</button>}
    </div>
    {scopes.length>0 && <details className="review-scopes" open={review.needsVolume || review.needsRule}><summary>此卷申请授权的目录范围（{scopes.length}）</summary><p>以下是实际授权的目录，不只是本次清单中的文件。只有预览文件会在本次确认中处理。</p>
       <ul>{scopes.map((v:string)=><li key={v}>{v}</li>)}</ul></details>}
    <p className="review-notice">{review.consequenceSummary}</p>
    {(review.needsVolume || review.needsRule) && <div className="grant-panel">
      <strong>尚缺持久授权</strong><p>允许后，授权将保留至你在磁盘或规则设置中撤回；新范围可能替换原有范围。授权本身不清理文件。</p>
      {review.needsVolume ? <button type="button" disabled={busy} onClick={()=>onGrant('volume')}>允许此卷受控写入</button>
        : <button type="button" disabled={busy} onClick={()=>onGrant('rule')}>仅授权此卷的本条规则</button>}
    </div>}
    <label className="review-check"><input type="checkbox" disabled={busy} checked={checked} onChange={e=>setChecked(e.target.checked)}/>我已核对文件清单、目标及影响</label>
    {error && <p role="alert" className="review-error">{error}</p>}
    <div className="review-actions"><button autoFocus type="button" disabled={busy} onClick={onClose}>取消</button>
      <button type="button" className="primary" disabled={!checked || busy || review.needsVolume || review.needsRule || files.length === 0} onClick={onCommit}>{busy?'处理中…':label} <ArrowRight size={15}/></button>
    </div>
  </dialog>
}
