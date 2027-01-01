import * as cognito from 'aws-cdk-lib/aws-cognito';

/**
 * The user attributes an app client of the portal user pool can write
 * (`WriteAttributes`): what a signed-in user may change on their own account
 * with their access token, and what Amazon Cognito may set through the client
 * when a user signs in through an identity provider.
 *
 * A client that signs users in with the user pool alone names `email`,
 * `given_name` and `family_name`. They are the pool's required attributes,
 * which Cognito lets every client write, and the sign-in page supplies the
 * two names with a first password when an account lacks them. `custom:role`
 * is written by the User Manager with AWS credentials, which no client's
 * list limits, and no code of the portal writes `custom:groups`.
 *
 * A client that signs users in through the SAML provider (`federated`) gets
 * no list. Without `WriteAttributes` a client can write every attribute of
 * the pool, so Cognito can set each attribute that the provider's mapping
 * names when a user signs in through it.
 *
 * Both app clients of the pool (lib/auth-stack.ts, lib/mcp-stack.ts) take
 * their list from here: attributes belong to the pool, so a value written
 * through one client appears in the tokens of every client.
 */
export function appClientWriteAttributes(federated: boolean): cognito.ClientAttributes | undefined {
  if (federated) {
    return undefined;
  }
  return new cognito.ClientAttributes().withStandardAttributes({
    email: true,
    givenName: true,
    familyName: true,
  });
}
