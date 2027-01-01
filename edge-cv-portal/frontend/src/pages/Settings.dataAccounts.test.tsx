/**
 * Settings → Data Accounts: the request that saves an edited record.
 *
 * `GET /data-accounts` returns a record's role ARN and external ID to a
 * PortalAdmin only. The Edit form sends the values it holds:
 *
 * - a record listed with its role ARN and external ID is saved with them;
 * - a record listed without them is saved without `role_arn` and
 *   `external_id`, so the stored values stay as they are.
 *
 * The other settings sections are stubbed: their own tests cover them.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import Settings from './Settings';

const { listDataAccounts, updateDataAccount, useAuthMock } = vi.hoisted(() => ({
  listDataAccounts: vi.fn(),
  updateDataAccount: vi.fn(),
  useAuthMock: vi.fn(),
}));

vi.mock('../services/api', () => ({
  apiService: { listDataAccounts, updateDataAccount },
}));

vi.mock('../contexts/AuthContext', () => ({
  useAuth: useAuthMock,
}));

vi.mock('../components/BedrockConfigurationSettings', () => ({
  default: () => <div>BEDROCK_SETTINGS_STUB</div>,
}));
vi.mock('../components/BuildInfrastructureSettings', () => ({
  default: () => <div>BUILD_SETTINGS_STUB</div>,
}));
vi.mock('../components/assistant/AssistantSettings', () => ({
  default: () => <div>ASSISTANT_SETTINGS_STUB</div>,
}));
vi.mock('../components/AutoLabelingSettings', () => ({
  default: () => <div>AUTO_LABELING_SETTINGS_STUB</div>,
}));
vi.mock('../components/assistant/assistantApi', () => ({
  assistantConfigured: () => false,
}));

// Made-up values. The account id is one AWS documentation uses.
const DATA_ACCOUNT = '111122223333';
const DATA_ROLE_ARN = `arn:aws:iam::${DATA_ACCOUNT}:role/DDAPortalDataAccessRole`;
const DATA_EXTERNAL_ID = 'made-up-external-id';

const DISPLAY_FIELDS = {
  data_account_id: DATA_ACCOUNT,
  name: 'Made-up data account',
  description: 'A record of the edit tests',
  region: 'us-west-2',
  status: 'active',
  created_at: 1,
  updated_at: 1,
};

/**
 * Open the Edit form of the one listed record and save it unchanged. Returns
 * the account id of the request and its body as JSON carries it.
 */
async function saveUnchanged() {
  render(<Settings />);
  await screen.findByText('Made-up data account');
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Save Changes' }));
  await waitFor(() => expect(updateDataAccount).toHaveBeenCalledTimes(1));
  const [accountId, body] = updateDataAccount.mock.calls[0];
  return [accountId, JSON.parse(JSON.stringify(body))];
}

beforeEach(() => {
  vi.clearAllMocks();
  updateDataAccount.mockResolvedValue({ data_account_id: DATA_ACCOUNT, message: 'updated' });
});

describe('Settings — saving an edited Data Account', () => {
  it('sends the role ARN and the external ID of a record listed with them', async () => {
    useAuthMock.mockReturnValue({ user: { role: 'PortalAdmin' } });
    listDataAccounts.mockResolvedValue({
      data_accounts: [
        { ...DISPLAY_FIELDS, role_arn: DATA_ROLE_ARN, external_id: DATA_EXTERNAL_ID, created_by: 'made-up-admin' },
      ],
      count: 1,
    });

    expect(await saveUnchanged()).toEqual([
      DATA_ACCOUNT,
      {
        data_account_id: DATA_ACCOUNT,
        name: 'Made-up data account',
        description: 'A record of the edit tests',
        region: 'us-west-2',
        role_arn: DATA_ROLE_ARN,
        external_id: DATA_EXTERNAL_ID,
      },
    ]);
  });

  it('sends neither for a record listed without them', async () => {
    useAuthMock.mockReturnValue({ user: { role: 'DataScientist' } });
    listDataAccounts.mockResolvedValue({ data_accounts: [DISPLAY_FIELDS], count: 1 });

    expect(await saveUnchanged()).toEqual([
      DATA_ACCOUNT,
      {
        data_account_id: DATA_ACCOUNT,
        name: 'Made-up data account',
        description: 'A record of the edit tests',
        region: 'us-west-2',
      },
    ]);
  });
});
