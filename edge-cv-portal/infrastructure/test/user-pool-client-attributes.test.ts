/**
 * The user attributes the portal app client can write: the `WriteAttributes`
 * of `dda-portal-client` in the AuthStack template, without and with the SAML
 * provider (lib/user-pool-client-attributes.ts). The MCP client's list is
 * asserted in mcp-stack.test.ts, on that file's fixture.
 *
 * `WriteAttributes` decides two things: which attributes a signed-in user may
 * change on their own account with their access token, and which attributes
 * Amazon Cognito may set through the client when a user signs in through an
 * identity provider. Without the property a client can write every attribute
 * of the pool.
 *
 * The AuthStack stages no asset, so this file needs no Docker and runs in
 * seconds.
 */
import * as fs from 'fs';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { AuthStack, AuthStackProps } from '../lib/auth-stack';

/** The pool's required attributes, as CloudFormation names them. */
const REQUIRED = ['email', 'family_name', 'given_name'];
/** What the SAML provider's mapping sets, as a client's list names it. */
const MAPPED = ['custom:groups', 'custom:role', ...REQUIRED];

const SSO_PROPS: AuthStackProps = {
  ssoEnabled: true,
  ssoMetadataUrl: 'https://example.com/metadata.xml',
  ssoProviderName: 'ExampleSSO',
};

function authTemplate(props?: AuthStackProps): Template {
  // One App per stack: Template.fromStack synthesizes the whole app.
  return Template.fromStack(new AuthStack(new cdk.App(), 'Auth', props));
}

function onlyResource(template: Template, type: string): any {
  const found = Object.values(template.findResources(type)) as any[];
  expect(found).toHaveLength(1);
  return found[0];
}

/** The client's WriteAttributes, sorted; undefined when it has none. */
function writeAttributes(template: Template): string[] | undefined {
  const list = onlyResource(template, 'AWS::Cognito::UserPoolClient').Properties.WriteAttributes;
  return list === undefined ? undefined : [...list].sort();
}

/** A client without the property can write every attribute of the pool. */
function canWrite(template: Template, attribute: string): boolean {
  const list = writeAttributes(template);
  return list === undefined || list.includes(attribute);
}

/** The pool schema's names, split into required and custom attributes. */
function poolAttributes(template: Template): { required: string[]; custom: string[] } {
  const schema = onlyResource(template, 'AWS::Cognito::UserPool').Properties.Schema as any[];
  return {
    required: schema.filter((attribute) => attribute.Required).map((attribute) => attribute.Name).sort(),
    custom: schema.filter((attribute) => attribute.Required === undefined).map((attribute) => attribute.Name).sort(),
  };
}

describe('the portal app client of a default deploy', () => {
  const template = authTemplate();

  test('names the attributes it can write: email, given_name and family_name', () => {
    expect(writeAttributes(template)).toEqual(REQUIRED);
  });

  test('its list is the required attributes of the pool, and no custom attribute', () => {
    expect(writeAttributes(template)).toEqual(poolAttributes(template).required);
    expect(canWrite(template, 'custom:role')).toBe(false);
    expect(canWrite(template, 'custom:groups')).toBe(false);
  });

  test('the names a first sign-in supplies with a new password stay writable', () => {
    // The first-login form of frontend/src/pages/Login.tsx sends given_name
    // and family_name with the NEW_PASSWORD_REQUIRED answer when the account
    // lacks them.
    expect(canWrite(template, 'given_name')).toBe(true);
    expect(canWrite(template, 'family_name')).toBe(true);
    expect(canWrite(template, 'email')).toBe(true);
  });

  test('role and groups stay custom attributes of the pool, and the client reads every attribute', () => {
    expect(poolAttributes(template).custom).toEqual(['groups', 'role']);
    // No ReadAttributes: the ID token keeps the custom:role claim the
    // frontend shows.
    expect(onlyResource(template, 'AWS::Cognito::UserPoolClient').Properties.ReadAttributes).toBeUndefined();
  });

  test('signs users in with the user pool only', () => {
    template.resourceCountIs('AWS::Cognito::UserPoolIdentityProvider', 0);
    expect(onlyResource(template, 'AWS::Cognito::UserPoolClient').Properties.SupportedIdentityProviders).toEqual([
      'COGNITO',
    ]);
  });
});

describe('the portal app client of an SSO-enabled deploy', () => {
  const template = authTemplate(SSO_PROPS);

  test('has no list of the attributes it can write; without the provider the same client names the three', () => {
    expect(onlyResource(template, 'AWS::Cognito::UserPoolClient').Properties).not.toHaveProperty('WriteAttributes');
    // The provider is the only difference to a default deploy.
    expect(writeAttributes(authTemplate())).toEqual(REQUIRED);
  });

  test('the SAML provider and its attribute mapping are unchanged', () => {
    const provider = onlyResource(template, 'AWS::Cognito::UserPoolIdentityProvider');
    expect(provider.Properties.ProviderType).toBe('SAML');
    expect(provider.Properties.ProviderName).toBe('ExampleSSO');
    expect(provider.Properties.AttributeMapping).toEqual({
      email: 'http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress',
      given_name: 'http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname',
      family_name: 'http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname',
      groups: 'http://schemas.xmlsoap.org/claims/Group',
      role: 'http://schemas.microsoft.com/ws/2008/06/identity/claims/role',
    });
  });

  test('the client can write every pool attribute the mapping names', () => {
    const provider = onlyResource(template, 'AWS::Cognito::UserPoolIdentityProvider');
    const { custom } = poolAttributes(template);
    // In a client's list a custom attribute's name takes the custom: prefix.
    const mapped = Object.keys(provider.Properties.AttributeMapping).map((name) =>
      custom.includes(name) ? `custom:${name}` : name,
    );
    expect(mapped.sort()).toEqual(MAPPED);
    for (const attribute of mapped) {
      expect(canWrite(template, attribute)).toBe(true);
    }
  });

  test('the client offers the provider beside the user pool', () => {
    const client = onlyResource(template, 'AWS::Cognito::UserPoolClient');
    expect(client.Properties.SupportedIdentityProviders).toHaveLength(2);
    expect(client.Properties.SupportedIdentityProviders).toContain('COGNITO');
    expect(JSON.stringify(client.Properties.SupportedIdentityProviders)).toContain('SamlProvider');
    expect(client.DependsOn).toEqual(expect.arrayContaining([expect.stringContaining('SamlProvider')]));
  });
});

describe('SSO switched on without a metadata URL', () => {
  test('creates no provider, and the client has the list of a default deploy', () => {
    const template = authTemplate({ ssoEnabled: true });
    template.resourceCountIs('AWS::Cognito::UserPoolIdentityProvider', 0);
    expect(writeAttributes(template)).toEqual(REQUIRED);
  });
});

describe('every app client of the pool takes its list from one place', () => {
  test('the two stacks that create a client pass appClientWriteAttributes', () => {
    const libDir = path.join(__dirname, '..', 'lib');
    const creators = fs
      .readdirSync(libDir)
      .filter((file) => file.endsWith('.ts') && !file.endsWith('.d.ts'))
      .filter((file) =>
        /new cognito\.(?:Cfn)?UserPoolClient\(|\.addClient\(/.test(fs.readFileSync(path.join(libDir, file), 'utf8')),
      );
    expect(creators.sort()).toEqual(['auth-stack.ts', 'mcp-stack.ts']);
    for (const file of creators) {
      const source = fs.readFileSync(path.join(libDir, file), 'utf8');
      expect(source.match(/new cognito\.UserPoolClient\(/g)).toHaveLength(1);
      expect(source).toMatch(/writeAttributes: appClientWriteAttributes\(/);
    }
  });
});
