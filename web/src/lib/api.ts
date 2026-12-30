async function request<T>(path:string,method:'GET'|'POST'|'DELETE',body?:unknown):Promise<T> {
  // The native HTTP session is scoped to this loopback origin. No API keys or passwords in URLs.
  if(!path.startsWith('/api/') || path.includes('://')) throw new Error('请求不是本机 API。')
  const res=await fetch(path,{method,credentials:'same-origin',cache:'no-store',
    headers:{Accept:'application/json',...(method==='POST'?{'Content-Type':'application/json'}:{})},
    ...(method==='POST'?{body:JSON.stringify(body ?? {})}:{})})
  const data=await res.json().catch(()=>null)
  if(!res.ok || data===null || data?.ok===false) {
    const detail=data?.error ?? data?.detail
    const message=typeof detail==='string'?detail:
      Array.isArray(detail)?detail.map((item:any)=>typeof item?.msg==='string'?item.msg:'请求参数不符合要求').join('；'):
      '本地引擎未返回有效结果'
    throw new Error((data?.code ? data.code+'：' : '')+message+(res.ok?'':'（HTTP '+res.status+'）'))
  }
  return data as T
}
export function apiGet<T=any>(path:string):Promise<T>{return request<T>(path,'GET')}
export function apiPost<T=any>(path:string,body:unknown={}):Promise<T>{return request<T>(path,'POST',body)}
export function apiDelete<T=any>(path:string):Promise<T>{return request<T>(path,'DELETE')}
