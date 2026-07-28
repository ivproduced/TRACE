import { type ClassValue, clsx } from "clsx"
import { twMerge } from "tailwind-merge"

/** Merge conditional Tailwind class names (clsx) and resolve conflicting utility classes (tailwind-merge). */
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}
