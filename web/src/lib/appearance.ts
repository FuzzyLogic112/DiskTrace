import { useEffect, useRef, useState } from 'react'
import { apiGet, apiPost } from './api'

export type Theme = 'system' | 'light' | 'dark'
type Preferences = {theme:Theme;scale:100|110;reduce_motion:boolean}
const defaults:Preferences={theme:'system',scale:100,reduce_motion:false}
function valid(raw:any): Preferences {
  return {theme:['light','dark','system'].includes(raw?.theme)?raw.theme:'system',
    scale:raw?.scale===110?110:100,reduce_motion:raw?.reduce_motion===true}
}
function cached():Preferences {
  try {return valid(JSON.parse(localStorage.getItem('dt:v110:appearance') || '{}'))} catch {return defaults}
}
export function useAppearance() {
  const [prefs,setPrefs]=useState<Preferences>(cached)
  const [systemReduce,setSystemReduce]=useState(()=>matchMedia('(prefers-reduced-motion: reduce)').matches)
  const [preferenceError,setPreferenceError]=useState('')
  const state=useRef(prefs), changed=useRef(false), queue=useRef(Promise.resolve())
  useEffect(()=>{
    let active=true
    // Native windows use ephemeral loopback ports. Persist settings with the engine, not only localStorage.
    apiGet('/api/settings/appearance').then(raw=>{
      if(active && !changed.current){const next=valid(raw);state.current=next;setPrefs(next)}
    }).catch(()=>{if(active)setPreferenceError('未能读取本机外观设置，正在使用当前窗口设置。')})
    return ()=>{active=false}
  },[])
  function update(patch:Partial<Preferences>) {
    changed.current=true
    const next={...state.current,...patch};state.current=next;setPrefs(next);setPreferenceError('')
    try {localStorage.setItem('dt:v110:appearance',JSON.stringify(next))} catch { /* engine is authoritative */ }
    // Preserve edit order. Do not POST on mount, system-theme changes, or StrictMode re-renders.
    queue.current=queue.current.then(()=>apiPost('/api/settings/appearance',next)).then(()=>undefined)
      .catch(()=>{setPreferenceError('界面已更新，但本机设置未保存。')})
  }
  useEffect(()=>{
    const dark=matchMedia('(prefers-color-scheme: dark)'), motion=matchMedia('(prefers-reduced-motion: reduce)')
    const apply=()=>{document.documentElement.dataset.theme=prefs.theme==='system'?(dark.matches?'dark':'light'):prefs.theme;setSystemReduce(motion.matches)}
    apply();dark.addEventListener('change',apply);motion.addEventListener('change',apply)
    return ()=>{dark.removeEventListener('change',apply);motion.removeEventListener('change',apply)}
  },[prefs.theme])
  useEffect(()=>{document.documentElement.style.setProperty('--dt-zoom',String(prefs.scale/100))},[prefs.scale])
  return {theme:prefs.theme,setTheme:(theme:Theme)=>update({theme}),uiScale:String(prefs.scale),
    setUiScale:(s:'100'|'110')=>update({scale:s==='110'?110:100}),reduceMotion:prefs.reduce_motion||systemReduce,
    userReduce:prefs.reduce_motion,setReduceMotion:(yes:boolean)=>update({reduce_motion:yes}),systemReduce,preferenceError}
}
