import { createContext, useContext } from "react"
import type { FileImages } from "@/lib/api/useFileImages"

export const ImagesContext = createContext<FileImages | null>(null)
export const useReportImages = () => useContext(ImagesContext)
