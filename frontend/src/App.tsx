import { lazy, Suspense } from 'react'
import { Brand, Loading } from './ui'
import { Link, Route, Routes, useLocation } from 'react-router-dom'
import { Landing } from './Landing'
import { Discovery } from './Discovery'

const Workspace = lazy(() => import('./itinerary/Workspace').then(module => ({ default: module.Workspace })))

export function App() {
  const location = useLocation()
  return <>
    {!/^\/trips\/[^/]+\/itinerary\/?$/.test(location.pathname) && <header className="site-header">
      <div className="shell header-inner">
        <Brand />
        <nav aria-label="Main navigation">
          <a href="/#trips" className="nav-link">My trips</a>
          <Link to="/" className="nav-action">Plan a trip</Link>
        </nav>
      </div>
    </header>}
    <Routes>
      <Route path="/" element={<Landing />} />
      <Route path="/trips/:id" element={<Discovery key={location.pathname} />} />
      <Route path="/trips/:id/itinerary" element={<Suspense fallback={<main className="shell simple"><Loading>Opening itinerary workspace...</Loading></main>}><Workspace key={location.pathname} /></Suspense>} />
      <Route path="*" element={<main className="shell panel not-found"><h1>Page not found</h1><Link to="/">Back to Traveller AI</Link></main>} />
    </Routes>
  </>
}
