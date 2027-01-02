/*
 *
 * Copyright 2025 Amazon Web Services, Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 *  You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 *  Unless required by applicable law or agreed to in writing, software
 *  distributed under the License is distributed on an "AS IS" BASIS,
 *  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 *
 */

import {
  AppLayout,
  BreadcrumbGroup,
  Flashbar,
} from "@cloudscape-design/components";
import React, { useEffect } from "react";
import { useMatches, Outlet, useNavigate, useLocation } from "react-router-dom";
import SideNav from "./SideNav";
import { AppLayoutContext } from "./AppLayoutContext";
import { Notification, RouteHandle } from "./types";
import TopNav from "./TopNav";
import { isDynamicRouter } from "components/utils";
import { useQuery } from "@tanstack/react-query";
import { getStation } from "api/Station";
import { getGpuPower } from "api/SystemHealthAPI";
import { HEALTH_PAGE_API_TIMEOUT } from "components/application-health/constants";
import { GpuPower } from "components/application-health/types";
import { TableTypes, styleConstants } from "./constants";

/**
 * The banner of a Standstill (rainier-vl-engine-support, design DD19): a
 * power transition of the GPU that does not end, during which nothing of the
 * station that needs the GPU can run. The banner names the status, since
 * when, and the reboot of the device that ends it, which the operator
 * triggers. It cannot be dismissed: it shows as long as the station reports
 * the Standstill.
 *
 * No banner for a reading of null, which a station without the route gives,
 * before the first reading, and outside a Standstill.
 */
function standstillNotifications(gpuPower?: GpuPower | null): Notification[] {
  if (!gpuPower?.standstill_since) {
    return [];
  }
  return [
    {
      id: "gpu-standstill",
      type: "error",
      dismissible: false,
      content:
        `The GPU's power status has read ${gpuPower.runtime_status} since ` +
        `${gpuPower.standstill_since}. That is a power transition of the GPU ` +
        "that does not end, which a backend restart does not end: reboot the " +
        "device.",
    },
  ];
}

export default function Layout(): JSX.Element {
  const location = useLocation();
  const hashValue = location.hash.substring(1);
  const matches = useMatches();
  const breadcrumbs = matches
    // Filters out matches that don't have handle or crumb
    .filter((match) => (match.handle as RouteHandle)?.breadcrumb)
    .map((match) => {
      const breadcrumbValue = (match.handle as RouteHandle).breadcrumb;
      return {
        text: isDynamicRouter(breadcrumbValue)
          // Get hash value from URL if current breadcrumb is defined as dynamic router 
          ? decodeURIComponent(new URLSearchParams(hashValue).get(breadcrumbValue.substring(1)) || "-")
          : breadcrumbValue,
        href: match.pathname,
      }
    });
  const navigate = useNavigate();
  const { openNavigation, setOpenNavigation, notifications, setTableInfo } =
    React.useContext(AppLayoutContext);

  const { data: station } = useQuery({
    queryKey: ["getStation"],
    queryFn: () => getStation(),
  });

  // The GPU's power status, read when the application opens and every 20 s
  // after while the page is visible. A station without the route answers
  // 404 once, after which getGpuPower() gives null without a request. A read
  // that fails in another way is repeated at the next 20 s and not before:
  // without `retry: false` the application's QueryClient would send three
  // more requests within seconds after each request that fails. A read that
  // does not end is given up after the time limit of the application-health
  // page's reads, and is then a read that failed: while one is pending no
  // other is sent, so the reads would stop until the page is loaded again.
  const { data: gpuPower } = useQuery({
    queryKey: ["getGpuPower"],
    queryFn: () => getGpuPower(HEALTH_PAGE_API_TIMEOUT),
    retry: false,
    refetchInterval: 20000,
  });

  /**
   * clean up history table info caches when navigate to pages which are not under path "/history"
   */
  useEffect(() => {
    if (!location.pathname.startsWith("/history")) {
      setTableInfo({
        tableType: TableTypes.RESULT_HISTORY,
        resetTablesOfType: true,
      })
    }
    if (!location.pathname.startsWith("/capture-results")) {
      setTableInfo({
        tableType: TableTypes.CAPTURE_HISTORY,
        resetTablesOfType: true,
      })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);

  return (
    <>
      <TopNav station={station} />
      <AppLayout
        breadcrumbs={
          <BreadcrumbGroup
            onClick={(event): void => {
              // Prevent full page navigation and use React Router's in-page navigation
              event.preventDefault();
              navigate(event.detail.href);
            }}
            items={breadcrumbs}
          />
        }
        navigation={<SideNav station={station} />}
        content={<Outlet />}
        toolsHide={true}
        navigationOpen={openNavigation}
        onNavigationChange={(): void => setOpenNavigation(!openNavigation)}
        stickyNotifications
        notifications={
          // The banner stands first: of stacked items the first is the one
          // that shows while the stack is closed.
          <Flashbar
            items={[...standstillNotifications(gpuPower), ...notifications]}
            stackItems
          />
        }
        maxContentWidth={styleConstants.MAX_CONTENT_WIDTH}
      />
    </>
  );
}
