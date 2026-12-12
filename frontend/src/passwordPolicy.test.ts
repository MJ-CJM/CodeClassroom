import { describe, expect, it } from 'vitest'
import { MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, PASSWORD_LENGTH_MESSAGE, validNewPassword } from './passwordPolicy'

describe('new password policy', () => {
  it.each([[7, false], [8, true], [128, true], [129, false]])('length %i is valid: %s', (length, accepted) => {
    expect(validNewPassword('P'.repeat(Number(length)))).toBe(accepted)
  })
  it('counts Unicode characters consistently with the server', () => {
    expect(validNewPassword('😀'.repeat(7))).toBe(false)
    expect(validNewPassword('😀'.repeat(8))).toBe(true)
    expect(validNewPassword('😀'.repeat(128))).toBe(true)
    expect(validNewPassword('😀'.repeat(129))).toBe(false)
  })
  it('uses the same limits in the message', () => {
    expect(MIN_PASSWORD_LENGTH).toBe(8)
    expect(MAX_PASSWORD_LENGTH).toBe(128)
    expect(PASSWORD_LENGTH_MESSAGE).toContain('8–128')
  })
})
