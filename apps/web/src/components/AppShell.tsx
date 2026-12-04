"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { MeResponse, getIntegrationsHealth, getMe } from "@/lib/api";
import { clearToken, getToken } from "@/lib/auth";
import ChatLauncher from "@/components/chat/ChatLauncher";
import styles from "./AppShell.module.css";

const NAV_ITEMS = [
  { href: "/dashboard", label: "Websites" },
  { href: "/dashboard/assistant", label: "AI Assistant" },
  { href: "/dashboard/billing", label: "Billing" },
];

export default function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [me, setMe] = useState<MeResponse | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [broken, setBroken] = useState<string[]>([]);

  useEffect(() => {
    const token = getToken();
    if (!token) return;
    getMe(token)
      .then(setMe)
      .catch(() => {
        // Each page already redirects to /login on an invalid session;
        // the shell just has nothing to show in the account menu here.
      });
  }, []);

  // A Google connection that stopped working (for example after a Google password change) otherwise fails silently every night.
  const orgId = me?.organizations[0]?.id;
  useEffect(() => {
    const token = getToken();
    if (!token || !orgId) return;
    getIntegrationsHealth(token, orgId).then((h) => setBroken(h.needs_attention.map((i) => i.label))).catch(() => setBroken([]));
  }, [orgId, pathname]);

  function handleLogout() {
    clearToken();
    router.push("/login");
  }

  const orgName = me?.organizations[0]?.name;

  return (
    <div className={styles.shell}>
      {drawerOpen && (
        <div className={styles.scrim} onClick={() => setDrawerOpen(false)} aria-hidden="true" />
      )}

      <aside className={`${styles.sidebar} ${drawerOpen ? styles.sidebarOpen : ""}`}>
        <Link href="/dashboard" className={styles.brand} onClick={() => setDrawerOpen(false)}>
          RankPilot <span className={styles.brandAccent}>AI</span>
        </Link>

        <nav className={styles.nav} aria-label="Primary">
          <p className={styles.navGroupLabel}>Workspace</p>
          {NAV_ITEMS.map((item) => {
            const active = pathname === item.href;
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`${styles.navLink} ${active ? styles.navLinkActive : ""}`}
                aria-current={active ? "page" : undefined}
                onClick={() => setDrawerOpen(false)}
              >
                {item.label}
              </Link>
            );
          })}

          {orgName && (
            <Link
              href="/dashboard/organization"
              className={`${styles.navLink} ${pathname === "/dashboard/organization" ? styles.navLinkActive : ""}`}
              aria-current={pathname === "/dashboard/organization" ? "page" : undefined}
              onClick={() => setDrawerOpen(false)}
            >
              Agency overview
            </Link>
          )}

          {me?.user.is_super_admin && (
            <>
              <p className={styles.navGroupLabel}>Super Admin</p>
              <Link
                href="/dashboard/admin"
                className={`${styles.navLink} ${pathname === "/dashboard/admin" ? styles.navLinkActive : ""}`}
                aria-current={pathname === "/dashboard/admin" ? "page" : undefined}
                onClick={() => setDrawerOpen(false)}
              >
                Admin Dashboard
              </Link>
            </>
          )}

          {me?.user.is_platform_admin && (
            <>
              <p className={styles.navGroupLabel}>Platform admin</p>
              <Link
                href="/dashboard/admin/knowledge"
                className={`${styles.navLink} ${pathname === "/dashboard/admin/knowledge" ? styles.navLinkActive : ""}`}
                aria-current={pathname === "/dashboard/admin/knowledge" ? "page" : undefined}
                onClick={() => setDrawerOpen(false)}
              >
                Knowledge Base
              </Link>
            </>
          )}
        </nav>

        {me && (
          <div className={styles.sidebarFooter}>
            <div className={styles.sidebarOrg}>{orgName ?? "Workspace"}</div>
            <div className={styles.sidebarEmail}>{me.user.email}</div>
            <button type="button" className={styles.logoutButton} onClick={handleLogout}>
              Log out
            </button>
          </div>
        )}
      </aside>

      <div className={styles.main}>
        <header className={styles.topbar}>
          <button
            type="button"
            className={styles.menuButton}
            aria-label={drawerOpen ? "Close navigation" : "Open navigation"}
            aria-expanded={drawerOpen}
            onClick={() => setDrawerOpen((v) => !v)}
          >
            <span className={styles.menuIcon} aria-hidden="true">
              <span />
              <span />
              <span />
            </span>
          </button>
          <span className={styles.topbarBrandMobile}>RankPilot AI</span>
        </header>
        {broken.length > 0 && (
          <div role="alert" data-testid="reconnect-banner" style={{ background: "#fde1e1", color: "#8a1c1c", padding: "10px 16px", fontSize: 14 }}>
            <strong>{broken.join(" and ")} needs to be reconnected.</strong> Google stopped accepting the saved login (this happens after a password change), so RankPilot&apos;s data
            from it is going out of date. Open a project&apos;s <Link href="/dashboard" style={{ textDecoration: "underline" }}>Integrations</Link> and press Reconnect.
          </div>
        )}
        <div className={styles.content}>{children}</div>
      </div>

      {pathname !== "/dashboard/assistant" && <ChatLauncher organizationId={me?.organizations[0]?.id ?? null} />}
    </div>
  );
}
