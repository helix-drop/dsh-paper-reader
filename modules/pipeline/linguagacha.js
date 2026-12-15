import { existsSync } from 'node:fs'
import path from 'node:path'
import { spawn, spawnSync } from 'node:child_process'
import { resolvePythonBin } from '../../shared/runtime-env.js'
export async function discoverLinguaGacha(fetcher=fetch){
  for(const port of [54819,54820,54821,54822]){
    try{const response=await fetcher(`http://127.0.0.1:${port}/api/meta/version`,{signal:AbortSignal.timeout(1200)});if(!response.ok)continue;const value=await response.json();if(value.ok&&value.data?.version)return {found:true,url:`http://127.0.0.1:${port}`,version:value.data.version}}catch{}
  }
  return {found:false}
}
export function openLinguaGacha(){
  if(process.platform!=='darwin')throw new Error('自动启动 LinguaGacha 桌面应用仅支持 macOS；其他平台请手动启动或使用无头翻译引擎')
  const appPath=process.env.LINGUAGACHA_APP?.trim()||'/Applications/LinguaGacha.app'
  const result=spawnSync('/usr/bin/open',['-a',appPath],{timeout:5000})
  if(result.status!==0)throw new Error('无法打开已安装的 LinguaGacha')
  return {opened:true}
}

const adapters=new Map()
export async function adapterStatus(){const services=[];for(const [kind,port] of [['opencode',8768],['codex',8765],['xai',8769]]){let running=false;try{const r=await fetch(`http://127.0.0.1:${port}/health`,{signal:AbortSignal.timeout(1000)});const v=await r.json();running=r.ok&&typeof v.backend==='string'&&v.backend.includes(kind)}catch{}services.push({kind,port,running})}return {services}}
export async function startSubscriptionAdapter(root,kind){
  if(!['opencode','codex','xai'].includes(kind))throw new Error('适配器类型无效')
  if((await adapterStatus()).services.find(s=>s.kind===kind)?.running)return {running:true,reused:true,kind}
  if(adapters.has(kind))return {starting:true,kind}
  const script=path.join(root,'lingua',`${kind}_subscription_adapter.py`)
  if(!existsSync(script))throw new Error(`订阅适配器脚本不存在: ${script}`)
  const child=spawn(resolvePythonBin(),[script],{cwd:root,stdio:'ignore',detached:true})
  child.unref()
  adapters.set(kind,child);child.on('error',()=>adapters.delete(kind));child.on('close',()=>adapters.delete(kind));return {starting:true,kind}
}
