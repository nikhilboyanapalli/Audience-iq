import './globals.css';
import type { Metadata } from 'next';
export const metadata: Metadata = { title: 'Audience IQ 3.1 — Brand intelligence that remembers', description: 'Restaurant-first campaign intelligence and customer voice, powered by persistent brand memory.' };
export default function RootLayout({ children }: Readonly<{children: React.ReactNode}>) { return <html lang="en"><body>{children}</body></html>; }
