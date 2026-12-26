import { useEffect, lazy, Suspense } from 'react';
import { Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { useAuth } from './stores/auth';
import { useTheme } from './stores/theme';
import i18n from './i18n';
import { AppShell } from './components/layout/AppShell';
import { SearchPalette } from './components/SearchPalette';
import { ErrorBoundary } from './components/ErrorBoundary';
import { Login } from './pages/Login';
import { setSystemTimezone } from './lib/utils';

// Lazy-loaded dashboard pages
const Dashboard = lazy(() => import('./pages/Dashboard').then(m => ({ default: m.Dashboard })));
const AllOnus = lazy(() => import('./pages/AllOnus').then(m => ({ default: m.AllOnus })));
const ViewOnu = lazy(() => import('./pages/ViewOnu').then(m => ({ default: m.ViewOnu })));
const AddOnu = lazy(() => import('./pages/AddOnu').then(m => ({ default: m.AddOnu })));
const OltSettings = lazy(() => import('./pages/OltSettings').then(m => ({ default: m.OltSettings })));
const MikrotikSettings = lazy(() => import('./pages/MikrotikSettings').then(m => ({ default: m.MikrotikSettings })));
const UserManagement = lazy(() => import('./pages/UserManagement').then(m => ({ default: m.UserManagement })));
const Customization = lazy(() => import('./pages/Customization').then(m => ({ default: m.Customization })));
const RegisterWizard = lazy(() => import('./pages/RegisterWizard').then(m => ({ default: m.RegisterWizard })));
const ProvisionWizard = lazy(() => import('./pages/ProvisionWizard').then(m => ({ default: m.ProvisionWizard })));
const OltConfiguration = lazy(() => import('./pages/OltConfiguration').then(m => ({ default: m.OltConfiguration })));
const MyProfile = lazy(() => import('./pages/MyProfile').then(m => ({ default: m.MyProfile })));
const AlertSettings = lazy(() => import('./pages/AlertSettings').then(m => ({ default: m.AlertSettings })));
const FtthInfrastructure = lazy(() => import('./pages/FtthInfrastructure').then(m => ({ default: m.FtthInfrastructure })));
const Templates = lazy(() => import('./pages/Templates').then(m => ({ default: m.default })));
const DownDetector = lazy(() => import('./pages/DownDetector').then(m => ({ default: m.DownDetector })));
const AcsIntegration = lazy(() => import('./pages/AcsIntegration').then(m => ({ default: m.AcsIntegration })));
const Tr069Profile = lazy(() => import('./pages/Tr069Profile').then(m => ({ default: m.default })));
const ActionLogs = lazy(() => import('./pages/ActionLogs').then(m => ({ default: m.ActionLogs })));
const DevicesPage = lazy(() => import('./pages/Devices').then(m => ({ default: m.Devices })));
const DeviceDetailPage = lazy(() => import('./pages/DeviceDetail').then(m => ({ default: m.DeviceDetail })));
const IncidentsPage = lazy(() => import('./pages/Incidents').then(m => ({ default: m.Incidents })));
const IncidentDetailPage = lazy(() => import('./pages/IncidentDetail').then(m => ({ default: m.IncidentDetail })));
const AlertHistoryPage = lazy(() => import('./pages/AlertHistory').then(m => ({ default: m.AlertHistory })));
const Traffic = lazy(() => import('./pages/Traffic').then(m => ({ default: m.Traffic })));
const AiAssistant = lazy(() => import('./pages/AiAssistant').then(m => ({ default: m.AiAssistant })));
const AiAgentSettings = lazy(() => import('./pages/AiAgentSettings').then(m => ({ default: m.AiAgentSettings })));
const CloudflareTunnel = lazy(() => import('./pages/CloudflareTunnel').then(m => ({ default: m.CloudflareTunnel })));
const GuidePage = lazy(() => import('./pages/GuidePage').then(m => ({ default: m.GuidePage })));
const UnconfiguredOnus = lazy(() => import('./pages/UnconfiguredOnus').then(m => ({ default: m.UnconfiguredOnus })));
const OnuWizard = lazy(() => import('./pages/OnuWizard').then(m => ({ default: m.OnuWizard })));
const SystemUpdate = lazy(() => import('./pages/SystemUpdate').then(m => ({ default: m.SystemUpdate })));
const RouterLogs = lazy(() => import('./pages/RouterLogs').then(m => ({ default: m.RouterLogs })));
const OltLogs = lazy(() => import('./pages/OltLogs').then(m => ({ default: m.OltLogs })));
const AutoProvision = lazy(() => import('./pages/AutoProvision').then(m => ({ default: m.AutoProvision })));
const Reports = lazy(() => import('./pages/Reports').then(m => ({ default: m.Reports })));
const Terminal = lazy(() => import('./pages/Terminal').then(m => ({ default: m.Terminal })));

const routePermissions: Record<string, string> = {
  '/dashboard/onus/add': 'add_onu',
  '/dashboard/onus/register': 'add_onu',
  '/dashboard/onus/provision': 'add_onu',
  '/dashboard/onus/pre-config': 'add_onu',
  '/dashboard/onus/unconfigured': 'add_onu',
  '/dashboard/onus/wizard/register': 'add_onu',
  '/dashboard/onus/wizard/provision': 'add_onu',
  '/dashboard/onus/wizard/preconfig': 'add_onu',
  '/dashboard/settings/olts': 'settings_ip_olts',
  '/dashboard/settings/mikrotik': 'settings_ip_olts',
  '/dashboard/customization': 'customization',
  '/dashboard/users': 'manage_users',
  '/dashboard/templates': 'manage_templates',
  '/dashboard/templates/tr069-profile': 'manage_tr069',
  '/dashboard/down-detector': 'view_dashboard',
  '/dashboard/logs': 'manage_users',
  '/dashboard/settings/acs': 'manage_tr069',
  '/dashboard/settings/alerts': 'customization',
  // Cloudflare Tunnel and System Update backend routes are gated by
  // super_admin_required (not a regular permission), so the frontend guard
  // must match — a non-super-admin with manage_users/customization should
  // not see these pages even though the sidebar used to allow it.
  '/dashboard/settings/cloudflare': 'super_admin',
  '/dashboard/settings/update': 'super_admin',
  '/dashboard/settings/auto-provision': 'settings_ip_olts',
};

const routePatterns: { pattern: RegExp; perm: string }[] = [
  { pattern: /^\/dashboard\/settings\/olts\/\d+\/config$/, perm: 'settings_ip_olts' },
];

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  // React Router's own location, not window.location.pathname — the raw
  // browser API isn't guaranteed to reflect the in-flight route synchronously
  // with this render, which let the must_change_password redirect below
  // re-fire against a stale `path` and loop instead of settling.
  const { pathname: path } = useLocation();
  // Only gate on `loading` while we don't have a user yet (initial app boot).
  // fetchUser() is also called mid-session (e.g. after saving a profile
  // change) and toggles `loading` again without clearing `user` — gating on
  // `loading` alone would unmount the whole protected tree (AppShell + the
  // current page) into this spinner on every such call, wiping any unsaved
  // local state (like an in-progress edit on My Profile) for no reason.
  if (loading && !user) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[var(--bg-primary)]">
        <div className="flex flex-col items-center gap-4">
          <svg className="animate-spin h-8 w-8 text-accent" viewBox="0 0 24 24">
            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" fill="none" />
            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
          </svg>
          <p className="text-tx3 text-sm">Loading...</p>
        </div>
      </div>
    );
  }
  if (!user) return <Navigate to="/" replace />;

  // Force a password change for the seeded admin/admin123 account before
  // anything else in the app is usable — admin123 is a well-known default
  // credential. My Profile already has the password-change form, so this
  // just blocks every other route until must_change_password clears (the
  // backend clears it the moment a new password is actually saved).
  if (user.must_change_password && path !== '/dashboard/profile') {
    return <Navigate to="/dashboard/profile" replace />;
  }

  // Check route-specific permission
  let requiredPerm = routePermissions[path];
  if (!requiredPerm) {
    for (const rp of routePatterns) {
      if (rp.pattern.test(path)) { requiredPerm = rp.perm; break; }
    }
  }
  if (requiredPerm) {
    // 'super_admin' is a synthetic permission that only the super admin
    // (or an all_olt role, which the backend treats as equivalent) can
    // satisfy — matches the backend's super_admin_required decorator.
    if (requiredPerm === 'super_admin') {
      if (!user.is_super_admin) {
        const userPerms = new Set(user.permissions || []);
        if (!userPerms.has('all_olt')) {
          return <Navigate to="/dashboard" replace />;
        }
      }
    } else {
      const userPerms = new Set(user.permissions || []);
      if (!user.is_super_admin && !userPerms.has('all_olt') && !userPerms.has(requiredPerm)) {
        return <Navigate to="/dashboard" replace />;
      }
    }
  }

  return <>{children}</>;
}

export default function App() {
  const { fetchUser, user } = useAuth();

  // Hydrate per-user display preferences once the session resolves.
  // persist:false — the value already lives server-side, don't echo it back.
  useEffect(() => {
    if (!user) return;
    if (user.theme) useTheme.getState().set(user.theme, { persist: false });
    if (user.language) i18n.changeLanguage(user.language);
  }, [user]);

  useEffect(() => {
    const path = window.location.pathname || '/';
    const isPublicRoute = path === '/' || path === '/login';
    if (!isPublicRoute) {
      fetchUser();
    } else {
      useAuth.setState({ loading: false });
    }
    // Fetch system timezone for consistent date formatting
    fetch('/api/public/branding').then(r => r.json()).then(d => {
      if (d.timezone) setSystemTimezone(d.timezone);
    }).catch(() => {});
  }, [fetchUser]);

  return (
    <ErrorBoundary>
    <Suspense fallback={
      <div className="min-h-screen flex items-center justify-center bg-[var(--bg-primary)]">
        <div className="flex flex-col items-center gap-4">
          <svg className="animate-spin h-8 w-8 text-accent" viewBox="0 0 24 24">
            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" fill="none" />
            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
          </svg>
          <p className="text-tx3 text-sm">Loading...</p>
        </div>
      </div>
    }>
    <Routes>
      <Route path="/" element={<Navigate to="/login" replace />} />
      <Route path="/login" element={<Login />} />
      {/* Protected routes */}
      <Route
        path="/dashboard"
        element={
          <ProtectedRoute>
            <AppShell />
            <SearchPalette />
          </ProtectedRoute>
        }
      >
        <Route index element={<Dashboard />} />
        <Route path="onus" element={<AllOnus />} />
        <Route path="onus/add" element={<AddOnu />} />
        <Route path="onus/register" element={<RegisterWizard />} />
        <Route path="onus/provision" element={<ProvisionWizard />} />
        <Route path="onus/pre-config" element={<ProvisionWizard manualMode />} />
        <Route path="onus/unconfigured" element={<UnconfiguredOnus />} />
        <Route path="onus/wizard/register" element={<OnuWizard mode="register" />} />
        <Route path="onus/wizard/provision" element={<OnuWizard mode="provision" />} />
        <Route path="onus/wizard/preconfig" element={<OnuWizard mode="preconfig" />} />
        <Route path="onus/:id" element={<ViewOnu />} />
        <Route path="all-onus/view-c3-r/gpon/:oltId/:frame/:slot/:onuNum" element={<ViewOnu />} />
        <Route path="settings/olts" element={<OltSettings />} />
        <Route path="settings/mikrotik" element={<MikrotikSettings />} />
        <Route path="settings/olts/:oltId/config" element={<OltConfiguration />} />
        <Route path="customization" element={<Customization />} />
        <Route path="users" element={<UserManagement />} />
        <Route path="profile" element={<MyProfile />} />
        <Route path="settings/alerts" element={<AlertSettings />} />
        <Route path="settings/cloudflare" element={<CloudflareTunnel />} />
        <Route path="ai-assistant" element={<AiAssistant />} />
        <Route path="settings/ai" element={<AiAgentSettings />} />
        <Route path="settings/auto-provision" element={<AutoProvision />} />
        <Route path="alerts/history" element={<AlertHistoryPage />} />
        <Route path="devices" element={<DevicesPage />} />
        <Route path="devices/:id" element={<DeviceDetailPage />} />
        <Route path="incidents" element={<IncidentsPage />} />
        <Route path="incidents/:id" element={<IncidentDetailPage />} />
        <Route path="ftth" element={<FtthInfrastructure />} />
        <Route path="templates" element={<Templates />} />
        <Route path="templates/tr069-profile" element={<Tr069Profile />} />
        <Route path="settings/acs" element={<AcsIntegration />} />
        <Route path="acs/*" element={<Navigate to="/dashboard/settings/acs" replace />} />
        <Route path="down-detector" element={<DownDetector />} />
        <Route path="traffic" element={<Traffic />} />
        <Route path="logs" element={<ActionLogs />} />
        <Route path="reports" element={<Reports />} />
        <Route path="terminal" element={<Terminal />} />
        <Route path="guide" element={<GuidePage />} />
        <Route path="settings/update" element={<SystemUpdate />} />
        <Route path="olt-logs" element={<OltLogs />} />
        <Route path="router-logs" element={<RouterLogs />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </Suspense>
    </ErrorBoundary>
  );
}
