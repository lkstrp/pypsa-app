export const USERNAME_RULE = "Username cannot contain spaces, control characters or '@'."

/** Mirrors the server's username check, which runs on the trimmed value and answers a 422. */
export function hasForbiddenUsernameChar(value: string): boolean {
  return /[\s@\p{Cc}\p{Cf}]/u.test(value.trim())
}
