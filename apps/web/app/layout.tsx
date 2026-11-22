import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "QuantLab",
  description: "Local quantitative trading research and paper trading workspace.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><head><meta name="quantlab-source-revision" content={process.env.NEXT_PUBLIC_QUANTLAB_SOURCE_SHA} /></head><body>{children}</body></html>;
}
