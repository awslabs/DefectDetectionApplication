/**
 * Onboarding wizard: the registered Data Accounts of the "Select Data
 * Account" field (multi-account setup with a separate Data Account).
 *
 * `GET /data-accounts` returns an account's role ARN and external ID to a
 * PortalAdmin only, the role that can create a use case. The wizard offers
 * a registered account when the list carries both values:
 *
 * - such an account is offered, and the use case created after choosing it
 *   carries the account's ID, role ARN and external ID;
 * - an account listed without them is not offered, and the wizard asks for
 *   the three values as it does when no account is registered.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import UseCaseOnboarding from './UseCaseOnboarding';

const {
  listDataAccounts,
  listS3Buckets,
  createS3Bucket,
  getMyUsecases,
  verifyRole,
  createUseCase,
  useAuthMock,
} = vi.hoisted(() => ({
  listDataAccounts: vi.fn(),
  listS3Buckets: vi.fn(),
  createS3Bucket: vi.fn(),
  getMyUsecases: vi.fn(),
  verifyRole: vi.fn(),
  createUseCase: vi.fn(),
  useAuthMock: vi.fn(),
}));

vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/api')>();
  return {
    ...actual,
    apiService: {
      listDataAccounts,
      listS3Buckets,
      createS3Bucket,
      getMyUsecases,
      verifyRole,
      createUseCase,
    },
  };
});

vi.mock('../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../contexts/AuthContext')>();
  return { ...actual, useAuth: useAuthMock };
});

// Made-up values. The account ids are the ones AWS documentation uses.
const DATA_ACCOUNT = '111122223333';
const DATA_ROLE_ARN = `arn:aws:iam::${DATA_ACCOUNT}:role/DDAPortalDataAccessRole`;
const DATA_EXTERNAL_ID = 'made-up-external-id';
const USECASE_ACCOUNT = '444455556666';

/** The record as the list returns it to a PortalAdmin. */
const LISTED_WITH_ROLE_AND_EXTERNAL_ID = {
  data_account_id: DATA_ACCOUNT,
  name: 'Made-up data account',
  description: '',
  role_arn: DATA_ROLE_ARN,
  external_id: DATA_EXTERNAL_ID,
  region: 'us-east-1',
  status: 'active',
  created_at: 1,
  created_by: 'made-up-admin',
  updated_at: 1,
};

/** The same record as the list returns it to any other role. */
const LISTED_WITH_DISPLAY_FIELDS = {
  data_account_id: DATA_ACCOUNT,
  name: 'Made-up data account',
  description: '',
  region: 'us-east-1',
  status: 'active',
  created_at: 1,
  updated_at: 1,
};

const AUTO_FILLED = 'Account ID, Role ARN, and External ID auto-filled from registered data account.';

function renderWizard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <UseCaseOnboarding />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function next() {
  fireEvent.click(screen.getByRole('button', { name: 'Next' }));
  await settle();
}

/** Multi-account: Setup Type → Basic Information → Configure S3 Storage. */
async function toStorageStep() {
  renderWizard();
  await settle();
  await next();
  fireEvent.change(screen.getByPlaceholderText('e.g., Manufacturing Line 1 Defect Detection'), {
    target: { value: 'Line 3' },
  });
  await next();
}

function selectDataAccountField() {
  return createWrapper(document.body)
    .findAllFormFields()
    .find((field) => field.findLabel()?.getElement().textContent?.trim() === 'Select Data Account');
}

beforeEach(() => {
  vi.clearAllMocks();
  useAuthMock.mockReturnValue({ user: { user_id: 'u-1', role: 'PortalAdmin' } });
  listS3Buckets.mockResolvedValue({ buckets: [], count: 0 });
  getMyUsecases.mockResolvedValue({ usecases: [], total_count: 0, is_super_user: true });
  createUseCase.mockResolvedValue({ usecase: { usecase_id: 'uc-1', name: 'Line 3' }, message: 'created' });
});

describe('a registered Data Account listed with its role ARN and external ID', () => {
  it('is offered, and the created use case carries its three values', async () => {
    listDataAccounts.mockResolvedValue({ data_accounts: [LISTED_WITH_ROLE_AND_EXTERNAL_ID], count: 1 });
    await toStorageStep();

    const select = selectDataAccountField()?.findControl()?.findSelect();
    if (!select) throw new Error('No "Select Data Account" Select is rendered');
    select.openDropdown();
    select.selectOptionByValue(DATA_ACCOUNT);
    expect(await screen.findByText(AUTO_FILLED)).toBeInTheDocument();
    expect(screen.queryByLabelText('Data Account Role ARN')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Mark as Deployed' }));
    fireEvent.change(await screen.findByLabelText('AWS Account ID'), {
      target: { value: USECASE_ACCOUNT },
    });
    fireEvent.change(screen.getByLabelText('Role ARN'), {
      target: { value: `arn:aws:iam::${USECASE_ACCOUNT}:role/DDAPortalAccessRole` },
    });
    fireEvent.change(screen.getByLabelText('External ID'), { target: { value: 'made-up-usecase-external-id' } });
    for (const input of screen.getAllByPlaceholderText(/my-.*-bucket/)) {
      fireEvent.change(input, { target: { value: 'line3-bucket' } });
    }
    await next();
    await screen.findByText('Configuration Summary');
    fireEvent.click(screen.getByRole('button', { name: 'Create Use Case' }));
    await waitFor(() => expect(createUseCase).toHaveBeenCalledTimes(1));

    expect(createUseCase.mock.calls[0][0]).toMatchObject({
      data_account_id: DATA_ACCOUNT,
      data_account_role_arn: DATA_ROLE_ARN,
      data_account_external_id: DATA_EXTERNAL_ID,
    });
  });
});

describe('a registered Data Account listed with its display fields', () => {
  it('is not offered, and the wizard asks for the three values', async () => {
    listDataAccounts.mockResolvedValue({ data_accounts: [LISTED_WITH_DISPLAY_FIELDS], count: 1 });
    await toStorageStep();

    expect(selectDataAccountField()).toBeUndefined();
    expect(screen.queryByText(AUTO_FILLED)).not.toBeInTheDocument();
    expect(screen.getByLabelText('Data Account ID')).toHaveValue('');
    expect(screen.getByLabelText('Data Account Role ARN')).toHaveValue('');
    expect(screen.getByLabelText('Data Account External ID')).toHaveValue('');
  });
});
