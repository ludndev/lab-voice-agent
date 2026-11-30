import type { Metadata } from "next";
import { SettingsPage } from "@/components/settings-page";

export const metadata: Metadata = { title: "Paramètres · Administration · Voice lab" };

export default function Page() {
  return <SettingsPage />;
}
