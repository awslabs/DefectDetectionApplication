# SSO Integration Setup Guide

This guide explains how to configure Single Sign-On (SSO) integration with the Edge CV Portal using SAML 2.0 or OIDC.

## Overview

The Portal supports flexible authentication options:
1. **Cognito User Pool only** (default) - Users authenticate directly with Cognito
2. **Cognito + SAML Federation** - Users authenticate via company SSO (Okta, Azure AD, etc.)
3. **Cognito + OIDC Federation** - Users authenticate via OIDC-compliant identity providers

## Environment Variables

Configure these environment variables before deploying the auth stack:

```bash
# SSO Configuration
export SSO_ENABLED=true                                    # Enable SSO integration
export SSO_METADATA_URL=https://your-idp.com/metadata.xml  # SAML metadata URL
export SSO_PROVIDER_NAME=YourCompanySSO                   # Display name for SSO provider
export COGNITO_DOMAIN_PREFIX=your-company-dda-portal      # Unique domain prefix

# Optional: Frontend URLs (will be configured automatically if not set)
export FRONTEND_URL=https://your-domain.com               # Production frontend URL
```

## Supported Identity Providers

### Okta
```bash
export SSO_ENABLED=true
export SSO_METADATA_URL=https://your-org.okta.com/app/abc123/sso/saml/metadata
export SSO_PROVIDER_NAME=Okta
```

### Azure Active Directory
```bash
export SSO_ENABLED=true
export SSO_METADATA_URL=https://login.microsoftonline.com/your-tenant-id/federationmetadata/2007-06/federationmetadata.xml
export SSO_PROVIDER_NAME=AzureAD
```

### Google Workspace
```bash
export SSO_ENABLED=true
export SSO_METADATA_URL=https://accounts.google.com/o/saml2/idp?idpid=your-idp-id
export SSO_PROVIDER_NAME=GoogleWorkspace
```

## SAML Attribute Mapping

The Portal expects these SAML attributes from your identity provider:

| Portal Attribute | SAML Claim | Description |
|------------------|------------|-------------|
| email | http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress | User email address |
| given_name | http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname | First name |
| family_name | http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname | Last name |
| groups | http://schemas.xmlsoap.org/claims/Group | Group memberships |
| role | http://schemas.microsoft.com/ws/2008/06/identity/claims/role | User role |

## Role Mapping

Configure your identity provider to send group/role information that maps to Portal roles:

| IdP Group/Role | Portal Role | Permissions |
|----------------|-------------|-------------|
| portal-admins | PortalAdmin | Full access to all use cases |
| cv-data-scientists | DataScientist | Labeling, training, model registry |
| cv-operators | Operator | Deployments, device management |
| cv-viewers | Viewer | Read-only access |

### Roles and the portal's registry

A new install starts with registry enforcement on
([ADMIN_GUIDE.md, "The enforcement flag"](../ADMIN_GUIDE.md#the-enforcement-flag)).
With enforcement on, a user's portal role is the role in the account's row of
the Portal_Identity registry, and the role or group that the identity provider
sends grants nothing. A user who signs in through the provider for the first
time has no row yet and is refused every route. Once the users have signed in,
`edge-cv-portal/backfill_portal_registry.py` writes the missing rows
([Backfilling the registry](../ADMIN_GUIDE.md#backfilling-the-registry-before-enforcement)):
its dry run lists every account with the role it would get, which is the
account's `custom:role` attribute, or `Viewer` without one. Review each role
before you apply the plan.

With SSO enabled, an app client that lists the provider has no list of the
attributes it can write and can write every attribute of the user pool, so
Amazon Cognito can set the attributes mapped above through it when a user
signs in through the provider. The clients of a portal without SSO name
`email`, `given_name` and `family_name`. Run an SSO deployment with registry
enforcement on.

## Deployment Steps

1. **Configure Environment Variables**
   ```bash
   export SSO_ENABLED=true
   export SSO_METADATA_URL=https://your-idp.com/metadata.xml
   export SSO_PROVIDER_NAME=YourCompanySSO
   export COGNITO_DOMAIN_PREFIX=your-company-dda-portal
   ```

2. **Deploy Auth Stack**
   ```bash
   cd infrastructure
   npm run build
   cdk deploy EdgeCVPortalAuthStack
   ```

   > Deploying the whole portal with `deploy-portal.sh`? Export the `SSO_*` variables above and pass `--sso` instead (from `edge-cv-portal/`: `./deploy-portal.sh single-account --sso`). It forwards `--sso` and the `SSO_METADATA_URL`, `SSO_PROVIDER_NAME` and `COGNITO_DOMAIN_PREFIX` variables to `infrastructure/deploy-auth.sh`, which deploys this stack.

3. **Configure Identity Provider**
   - Add the Cognito SAML endpoint as a service provider in your IdP
   - Configure attribute mappings as shown above
   - Set up group/role assignments for users

4. **Update Frontend Configuration**
   - The auth stack outputs will include the necessary configuration
   - Update your frontend deployment with the new auth settings

## Testing SSO Integration

1. **Verify Deployment**
   ```bash
   # Check that the identity provider was created
   aws cognito-idp list-identity-providers --user-pool-id <your-pool-id>
   ```

2. **Test Login Flow**
   - Navigate to the Cognito hosted UI
   - Click on your SSO provider
   - Complete authentication with your company credentials
   - Verify that user attributes are mapped correctly

3. **Verify Role Mapping**
   - Check that group memberships are correctly mapped to Portal roles
   - Test access controls with different user roles

## Troubleshooting

### Common Issues

1. **SAML Metadata URL not accessible**
   - Ensure the metadata URL is publicly accessible
   - Check firewall rules and network connectivity

2. **Attribute mapping issues**
   - Verify that your IdP sends the expected SAML attributes
   - Check attribute names match the configuration

3. **Domain prefix conflicts**
   - Cognito domain prefixes must be globally unique
   - Try a different prefix if deployment fails

4. **Role mapping not working**
   - Verify group/role claims are included in SAML assertion
   - Check that attribute mapping configuration is correct

### Debug Commands

```bash
# Check Cognito configuration
aws cognito-idp describe-user-pool --user-pool-id <pool-id>

# List identity providers
aws cognito-idp list-identity-providers --user-pool-id <pool-id>

# Check user attributes after login
aws cognito-idp admin-get-user --user-pool-id <pool-id> --username <username>
```

## Security Considerations

1. **SAML Signing**
   - Ensure SAML assertions are signed by your IdP
   - Verify certificate validity and rotation procedures

2. **Attribute Validation**
   - Validate that group/role attributes cannot be spoofed
   - Implement proper access controls in your IdP

3. **Session Management**
   - Configure appropriate session timeouts
   - Implement proper logout procedures

4. **Audit Logging**
   - Monitor authentication events in CloudTrail
   - Set up alerts for failed authentication attempts

## Next Steps

After SSO is configured:
1. Deploy the remaining infrastructure stacks
2. Configure use case assignments for users
3. Set up role-based access controls
4. Test the complete authentication flow