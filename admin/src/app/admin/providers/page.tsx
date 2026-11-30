import type { Metadata } from "next";
import { ProvidersPage } from "@/components/providers-page";

export const metadata: Metadata = { title: "Providers · Administration · Voice lab" };

export default function Page() {
  return <ProvidersPage />;
}
