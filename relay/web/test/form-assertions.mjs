import assert from 'node:assert/strict'

// SSR renders icons before or after the label. Test the matching control, regardless of attribute order.
export function assertButtonDisabled(html, label, disabled = true) {
  const buttons = Array.from(html.matchAll(/<button\b([^>]*)>([\s\S]*?)<\/button>/g))
  const matches = buttons.filter(
    ([, , content]) => content.replace(/<[^>]*>/g, '').trim() === label,
  )
  assert.equal(matches.length, 1, 'Expected exactly one button labelled ' + label)
  assert.equal(/(?:^|\s)disabled(?:=|\s|$)/.test(matches[0][1]), disabled, label)
}
