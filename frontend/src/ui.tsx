import { AlertCircle, LoaderCircle } from 'lucide-react'
import type { ReactNode } from 'react'

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}</label>
}
export function Notice({ children }: { children: ReactNode }) {
  return <div className="notice" role="alert"><AlertCircle size={17} /><div>{children}</div></div>
}
export function Loading({ children }: { children: ReactNode }) {
  return <div className="loading" role="status"><LoaderCircle size={17} />{children}</div>
}
