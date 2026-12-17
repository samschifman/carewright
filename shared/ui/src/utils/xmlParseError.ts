/** Return the XML parser's message if `xml` is not well-formed, otherwise null. */
export function xmlParseError(xml: string): string | null {
  const document = new DOMParser().parseFromString(xml, "application/xml");
  const parserError = document.querySelector("parsererror");
  if (!parserError) return null;
  // Chromium wraps the message in "This page contains the following errors" headings.
  const detail = parserError.querySelector("div")?.textContent ?? parserError.textContent;
  return detail?.trim() || "XML is malformed";
}
