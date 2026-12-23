import {createRoot} from 'react-dom/client'
import {App} from './App'
import '../styles/globals.css'
import '../styles/fonts.css'
createRoot(document.getElementById('root')!).render(<App/>);
requestAnimationFrame(() => setTimeout(() => document.getElementById('dialog-warmup')?.remove(), 300));
