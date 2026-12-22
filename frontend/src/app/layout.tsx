import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";
import { I18nProvider } from "@/lib/i18n";

const cinzel = localFont({
  src: "./fonts/cinzel.woff2",
  weight: "400 900",
  variable: "--font-cinzel",
  display: "swap",
});

const plusJakartaSans = localFont({
  src: "./fonts/plus-jakarta-sans.woff2",
  weight: "200 800",
  variable: "--font-sans",
  display: "swap",
});

const jetbrainsMono = localFont({
  src: "./fonts/jetbrains-mono.woff2",
  weight: "100 800",
  variable: "--font-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Path of Assistant - PoE 2 Build & Mechanics Workspace",
  description:
    "Local-first Path of Exile 2 build workspace with PoB2 & Mobalytics import, interactive passive tree, deterministic item DPS parser, and live wiki grounding.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`dark ${cinzel.variable} ${plusJakartaSans.variable} ${jetbrainsMono.variable}`}
    >
      <body className="bg-[#060506] font-sans text-[#eae3db] antialiased selection:bg-[#9a2c2c]/40 selection:text-[#f7ead9]">
        <I18nProvider>{children}</I18nProvider>
      </body>
    </html>
  );
}
