import type { Metadata } from "next";
import "./fonts/fonts.css";
import "./globals.css";
import { I18nProvider } from "@/lib/i18n";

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
      className="dark"
    >
      <body className="bg-[#060506] font-sans text-[#eae3db] antialiased selection:bg-[#9a2c2c]/40 selection:text-[#f7ead9]">
        <I18nProvider>{children}</I18nProvider>
      </body>
    </html>
  );
}
