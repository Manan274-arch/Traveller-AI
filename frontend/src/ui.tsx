import { AlertCircle, Compass, LoaderCircle, X } from 'lucide-react'
import { useEffect, useId, useRef, type ReactNode } from 'react'
import { Link } from 'react-router-dom'

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}</label>
}
export function Notice({ children }: { children: ReactNode }) {
  return <div className="notice" role="alert"><AlertCircle size={17} /><div>{children}</div></div>
}
export function Loading({ children }: { children: ReactNode }) {
  return <div className="loading" role="status"><LoaderCircle size={17} />{children}</div>
}

export function Brand({ compact = false }: { compact?: boolean }) {
  return <Link to="/" className="brand" aria-label="Traveller AI home">
    <span className="brand-mark"><Compass size={21} aria-hidden="true" /></span>
    {!compact && <span className="brand-name">Traveller <em>AI</em></span>}
  </Link>
}

export function Overlay({ title, open, close, drawer, children }: {
  title: string; open: boolean; close: () => void; drawer?: boolean; children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const heading = useId()
  useEffect(() => {
    const dialog = ref.current
    if (!dialog || open === dialog.open) return
    if (open) {
      if (dialog.showModal) dialog.showModal()
      else dialog.open = true
    } else if (dialog.close) dialog.close()
    else dialog.open = false
  }, [open])
  return <dialog ref={ref} aria-labelledby={heading} className={'overlay ' + (drawer ? 'drawer' : 'modal')}
    onCancel={event => { event.preventDefault(); close() }}
    onClick={event => { if (event.currentTarget === event.target) close() }}>
    <div className="overlay-inner">
      <header><h2 id={heading}>{title}</h2><button type="button" aria-label={'Close ' + title} className="icon-button" onClick={close}><X size={20} /></button></header>
      {children}
    </div>
  </dialog>
}
