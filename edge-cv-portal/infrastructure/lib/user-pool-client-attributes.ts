import * as cognito from 'aws-cdk-lib/aws-cognito';

/**
 * The user attributes an app client of the portal user pool can write
 * (`WriteAttributes`): what a signed-in user may change on their own account
 * with their access token, and what Amazon Cognito may set through the client
 * when a user signs in through an identity provider.
 *
 * Every client can write `email`, `given_name` and `family_name`. They are
 * the pool's required attributes, which Cognito lets every client write, and
 * the sign-in page supplies the two names with a first password when an
 * account lacks them.
 *
 * `custom:role` and `custom:groups` are written by the User Manager with
 * AWS credentials, which no client's list limits. A client lists them only
 * when it signs users in through the SAML provider (`federated`), because
 * that provider's attribute mapping sets them at sign-in and Cognito needs
 * the client's write access for it.
 *
 * Both app clients of the pool (lib/auth-stack.ts, lib/mcp-stack.ts) take
 * their list from here: attributes belong to the pool, so a value written
 * through one client appears in the tokens of every client.
 */
export function appClientWriteAttributes(federated: boolean): cognito.ClientAttributes {
  const attributes = new cognito.ClientAttributes().withStandardAttributes({
    email: true,
    givenName: true,
    familyName: true,
  });
  return federated ? attributes.withCustomAttributes('groups', 'role') : attributes;
}
