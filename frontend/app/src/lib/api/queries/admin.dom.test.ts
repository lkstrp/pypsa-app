/**
 * The admin hooks: which endpoint each write lands on and which cache keys it
 * refreshes. None of that is visible to tsc, so it is checked here.
 */
import { waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import {
  ME,
  apiRequests,
  recordInvalidations,
  renderAppHook,
  stubFetch,
} from "@/test/query-harness"
import { useAdminDeleteSession, useDisableUser, useEnableUser, useSetUserRole } from "./admin"

describe("admin writes", () => {
  const cases = [
    {
      name: "useSetUserRole",
      hook: useSetUserRole,
      vars: { userId: "u1", role: "admin" },
      request: { method: "PATCH", path: "/api/v1/admin/users/u1/role", body: { role: "admin" } },
      reply: ME as unknown,
      refreshes: ["admin", "users"],
    },
    {
      name: "useDisableUser",
      hook: useDisableUser,
      vars: "u1",
      request: { method: "POST", path: "/api/v1/admin/users/u1/disable" },
      reply: null,
      refreshes: ["admin", "users"],
    },
    {
      name: "useEnableUser",
      hook: useEnableUser,
      vars: "u1",
      request: { method: "POST", path: "/api/v1/admin/users/u1/enable" },
      reply: null,
      refreshes: ["admin", "users"],
    },
    {
      name: "useAdminDeleteSession",
      hook: useAdminDeleteSession,
      vars: "s1",
      request: { method: "DELETE", path: "/api/v1/admin/sessions/s1" },
      reply: null,
      refreshes: ["admin", "sessions"],
    },
  ]

  it.each(cases)("$name calls its endpoint and refreshes its list", async (c) => {
    const http = stubFetch()
    http.route(c.request.path, c.reply, c.reply ? 200 : 204)
    const { result, client } = renderAppHook(c.hook as typeof useEnableUser, { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate(c.vars as string)
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject(c.request)
    expect(invalidated).toEqual([c.refreshes])
  })
})
