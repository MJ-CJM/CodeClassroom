// Match Python/Pydantic character counts, including Unicode outside the BMP.
export const MIN_PASSWORD_LENGTH = 8
export const MAX_PASSWORD_LENGTH = 128
export const PASSWORD_LENGTH_MESSAGE = `密码长度须为 ${MIN_PASSWORD_LENGTH}–${MAX_PASSWORD_LENGTH} 个字符。`
export function validNewPassword(value: string): boolean {
  const length = Array.from(value).length
  return length >= MIN_PASSWORD_LENGTH && length <= MAX_PASSWORD_LENGTH
}
