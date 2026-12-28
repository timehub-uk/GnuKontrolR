import { lazy, Suspense } from 'react';
import { Routes, Route, Navigate, useLocation } from 'react-router-dom';
import ErrorBoundary from './components/ErrorBoundary';
import { AnimatePresence, motion } from 'framer-motion';
import { QueryClientProvider } from '@tanstack/react-query';
import { Toaster } from 'sonner';
import { queryClient } from './utils/queryClient';
import { AuthProvider, useAuth } from './context/AuthContext';
import Layout from './components/Layout';
import LoginPage            from './pages/LoginPage';

// Each page is its own download, fetched when it is first opened
const Dashboard = lazy(() => import('./pages/Dashboard'));
const DomainsPage = lazy(() => import('./pages/DomainsPage'));
const UsersPage = lazy(() => import('./pages/UsersPage'));
const DockerPage = lazy(() => import('./pages/DockerPage'));
const ServicesPage = lazy(() => import('./pages/ServicesPage'));
const MarketplacePage = lazy(() => import('./pages/MarketplacePage'));
const DnsPage = lazy(() => import('./pages/DnsPage'));
const FilesPage = lazy(() => import('./pages/FilesPage'));
const DatabasesPage = lazy(() => import('./pages/DatabasesPage'));
const EmailPage = lazy(() => import('./pages/EmailPage'));
const SslPage = lazy(() => import('./pages/SslPage'));
const LogsPage = lazy(() => import('./pages/LogsPage'));
const BackupsPage = lazy(() => import('./pages/BackupsPage'));
const TerminalPage = lazy(() => import('./pages/TerminalPage'));
const SettingsPage = lazy(() => import('./pages/SettingsPage'));
const AdminContentPage = lazy(() => import('./pages/AdminContentPage'));
const ActivityLogPage = lazy(() => import('./pages/ActivityLogPage'));
const SecurityPage = lazy(() => import('./pages/SecurityPage'));
const MenuPage = lazy(() => import('./pages/MenuPage'));
const AiAdminPage = lazy(() => import('./pages/AiAdminPage'));
const InternalToolsPage = lazy(() => import('./pages/InternalToolsPage'));
const DiagnosticPage = lazy(() => import('./pages/DiagnosticPage'));
const NotificationsPage = lazy(() => import('./pages/NotificationsPage'));
const NetworkingPage = lazy(() => import('./pages/NetworkingPage'));
const AiContainersPage = lazy(() => import('./pages/AiContainersPage'));
const CronsPage = lazy(() => import('./pages/CronsPage'));
const PlansPage = lazy(() => import('./pages/PlansPage'));
const MfaSetupPage = lazy(() => import('./pages/MfaSetupPage'));
const PrivacyPolicyPage = lazy(() => import('./pages/Privacy/PrivacyPolicyPage'));
const TermsOfServicePage = lazy(() => import('./pages/Privacy/TermsOfServicePage'));
const CookieConsentPage = lazy(() => import('./pages/Privacy/CookieConsentPage'));
const DataExportPage = lazy(() => import('./pages/Privacy/DataExportPage'));
const DataSubjectRequestPage = lazy(() => import('./pages/Privacy/DataSubjectRequestPage'));

const pageTransition = {
  initial:    { opacity: 0 },
  animate:    { opacity: 1 },
  exit:       { opacity: 0 },
  transition: { duration: 0.05, ease: 'easeOut' },
};

function Spinner({ className }) {
  return (
    <div className={`flex items-center justify-center ${className}`} role="status" aria-label="Loading">
      <div className="w-8 h-8 border-2 border-brand border-t-transparent rounded-full animate-spin" />
    </div>
  );
}

function Pg({ children }) {
  return (
    <motion.div {...pageTransition} className="h-full">
      <ErrorBoundary>
        <Suspense fallback={<Spinner className="h-64" />}>{children}</Suspense>
      </ErrorBoundary>
    </motion.div>
  );
}

function AnimatedRoutes() {
  const location = useLocation();
  return (
    <AnimatePresence mode="wait" initial={false}>
      <Routes location={location} key={location.pathname}>
        <Route path="/"              element={<Pg><Dashboard /></Pg>} />
        <Route path="/domains"       element={<Pg><DomainsPage /></Pg>} />
        <Route path="/users"         element={<Pg><UsersPage /></Pg>} />
        <Route path="/docker"        element={<Pg><DockerPage /></Pg>} />
        <Route path="/services"      element={<Pg><ServicesPage /></Pg>} />
        <Route path="/marketplace"   element={<Pg><MarketplacePage /></Pg>} />
        <Route path="/admin-content" element={<Pg><AdminContentPage /></Pg>} />
        <Route path="/dns"           element={<Pg><DnsPage /></Pg>} />
        <Route path="/files"         element={<Pg><FilesPage /></Pg>} />
        <Route path="/databases"     element={<Pg><DatabasesPage /></Pg>} />
        <Route path="/email"         element={<Pg><EmailPage /></Pg>} />
        <Route path="/ssl"           element={<Pg><SslPage /></Pg>} />
        <Route path="/security"      element={<Pg><SecurityPage /></Pg>} />
        <Route path="/logs"          element={<Pg><LogsPage /></Pg>} />
        <Route path="/backups"       element={<Pg><BackupsPage /></Pg>} />
        <Route path="/terminal"      element={<Pg><TerminalPage /></Pg>} />
        <Route path="/settings"      element={<Pg><SettingsPage /></Pg>} />
        <Route path="/activity-log"  element={<Pg><ActivityLogPage /></Pg>} />
        <Route path="/menu"          element={<Pg><MenuPage /></Pg>} />
        <Route path="/ai-admin"       element={<Pg><AiAdminPage /></Pg>} />
        <Route path="/internal-tools" element={<Pg><InternalToolsPage /></Pg>} />
        <Route path="/diagnostic"     element={<Pg><DiagnosticPage /></Pg>} />
        <Route path="/notifications"  element={<Pg><NotificationsPage /></Pg>} />
        <Route path="/networking"      element={<Pg><NetworkingPage /></Pg>} />
        <Route path="/ai-containers"   element={<Pg><AiContainersPage /></Pg>} />
        <Route path="/crons"          element={<Pg><CronsPage /></Pg>} />
        <Route path="/plans"          element={<Pg><PlansPage /></Pg>} />
        <Route path="/mfa"            element={<Pg><MfaSetupPage /></Pg>} />
        <Route path="/privacy/privacy-policy"  element={<Pg><PrivacyPolicyPage /></Pg>} />
        <Route path="/privacy/terms-of-service" element={<Pg><TermsOfServicePage /></Pg>} />
        <Route path="/privacy/cookies" element={<Pg><CookieConsentPage /></Pg>} />
        <Route path="/privacy/data-export" element={<Pg><DataExportPage /></Pg>} />
        <Route path="/privacy/dsar"   element={<Pg><DataSubjectRequestPage /></Pg>} />
      </Routes>
    </AnimatePresence>
  );
}

function Protected({ children }) {
  const { user, loading } = useAuth();
  if (loading) return <Spinner className="min-h-screen" />;
  return user ? children : <Navigate to="/login" replace />;
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <Toaster position="bottom-right" theme="dark" richColors closeButton />
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/*" element={
            <Protected>
              <Layout>
                <AnimatedRoutes />
              </Layout>
            </Protected>
          } />
        </Routes>
      </AuthProvider>
    </QueryClientProvider>
  );
}
