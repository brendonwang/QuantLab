import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Trading Research",
  description: "Research strategy workspace",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}
