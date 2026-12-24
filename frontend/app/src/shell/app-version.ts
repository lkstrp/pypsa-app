import { useEffect } from "react"
import { readJson, writeJson } from "@/lib/storage"
import { useAuth } from "@/lib/stores/auth"

/** The last /version payload, so the tooltip paints before the fetch resolves. */
const VERSION_CACHE_KEY = "pypsa-version-cache"

interface CachedVersion {
  version: string
  pypsa_version: string
}

const isCachedVersion = (v: unknown): v is CachedVersion =>
  !!v &&
  typeof v === "object" &&
  typeof (v as Partial<CachedVersion>).version === "string" &&
  typeof (v as Partial<CachedVersion>).pypsa_version === "string"

/** The app and PyPSA versions for the logo's tooltip, or null before any are known. */
export function useAppVersion(): [app: string, pypsa: string] | null {
  const { version: fresh } = useAuth()
  const version = fresh ?? readJson(VERSION_CACHE_KEY, isCachedVersion)

  useEffect(() => {
    if (!fresh) return
    const { version: v, pypsa_version } = fresh
    writeJson(VERSION_CACHE_KEY, { version: v, pypsa_version })
  }, [fresh])

  return version && [`App ${version.version}`, `PyPSA ${version.pypsa_version}`]
}
