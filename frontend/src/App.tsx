import { Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import Accounts from "./pages/Accounts";
import Dashboard from "./pages/Dashboard";
import Gmail from "./pages/Gmail";
import Migration from "./pages/Migration";
import Phone from "./pages/Phone";
import Scans from "./pages/Scans";
import SettingsPage from "./pages/Settings";

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Dashboard />} />
        <Route path="migration" element={<Migration />} />
        <Route path="phone" element={<Phone />} />
        <Route path="accounts" element={<Accounts />} />
        <Route path="gmail" element={<Gmail />} />
        <Route path="scans" element={<Scans />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="*" element={<Dashboard />} />
      </Route>
    </Routes>
  );
}
