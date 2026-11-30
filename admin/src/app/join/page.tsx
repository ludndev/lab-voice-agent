import type { Metadata } from "next";
import { JoinScreen } from "@/components/join/join-screen";

// The link carries a one-shot key: never leak the address in a Referer header, never index it.
export const metadata: Metadata = {
  title: "Rejoindre l'appel",
  referrer: "no-referrer",
  robots: { index: false, follow: false },
};

export default function JoinPage() {
  return <JoinScreen />;
}
