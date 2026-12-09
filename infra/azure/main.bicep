@description('Location for all resources')
param location string = 'centralindia'

@description('Environment name for Container Apps environment')
param environmentName string = 'codenexus-env'

@description('Web Gateway container image with tag')
param webImage string = 'ghcr.io/shahbaazcodes/codenexus-web-server:7267df73d2771ee85fdef42e587d85212b0c6262'

@description('MCP Core container image with tag')
param mcpImage string = 'ghcr.io/shahbaazcodes/codenexus-mcp-core:e4f7e9c3888745246bef6804fd9589ad7a0d2e7e'

@description('GHCR registry server')
param registryServer string = 'ghcr.io'

@description('GHCR registry username')
param registryUsername string = 'shahbaazcodes'

@description('GHCR registry personal access token (secure string)')
@secure()
param registryToken string

@description('API key for protected gateway endpoints (secure string)')
@secure()
param codenexusApiKey string

@description('Web Gateway container name')
param webContainerName string = 'web-gateway'

@description('MCP Core container name')
param mcpContainerName string = 'mcp-core'

@description('Web Gateway external port')
param webExternalPort int = 9000

@description('MCP Core container port')
param mcpContainerPort int = 8000

// Container Apps Environment
resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: environmentName
  location: location
  properties: {}
}

// MCP Core Container App (internal, no public ingress)
resource mcpCore 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'codenexus-mcp-core'
  location: location
  properties: {
    environmentId: env.id
    configuration: {
      ingress: {
        external: false
        targetPort: mcpContainerPort
      }
      activeRevisionsMode: 'Single'
      registries: [
        {
          server: registryServer
          username: registryUsername
          passwordSecretRef: 'ghcr-credentials'
        }
      ]
      secrets: [
        {
          name: 'ghcr-credentials'
          value: registryToken
        }
      ]
    }
    template: {
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
      containers: [
        {
          name: mcpContainerName
          image: mcpImage
          resources: {
            cpu: '0.25'
            memory: '0.5Gi'
          }
          env: [
            {
              name: 'MCP_BASE'
              value: 'http://0.0.0.0:8000'
            }
            {
              name: 'LLM_STUB'
              value: '1'
            }
            {
              name: 'LLM_ENABLED'
              value: '0'
            }
            {
              name: 'MCP_TIMEOUT'
              value: '5.0'
            }
            {
              name: 'QUARANTINE_PATH'
              value: '/app/logs/quarantine.jsonl'
            }
          ]
        }
      ]
    }
  }
}

// Web Gateway Container App (public ingress)
resource webGateway 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'codenexus-web-gateway'
  location: location
  properties: {
    environmentId: env.id
    configuration: {
      ingress: {
        external: true
        targetPort: webExternalPort
      }
      activeRevisionsMode: 'Single'
      registries: [
        {
          server: registryServer
          username: registryUsername
          passwordSecretRef: 'ghcr-credentials'
        }
      ]
      secrets: [
        {
          name: 'codenexus-api-key'
          value: codenexusApiKey
        }
        {
          name: 'ghcr-credentials'
          value: registryToken
        }
      ]
    }
    template: {
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
      containers: [
        {
          name: webContainerName
          image: webImage
          resources: {
            cpu: '0.25'
            memory: '0.5Gi'
          }
          env: [
            {
              name: 'MCP_BASE'
              value: format('http://codenexus-mcp-core.{0}:8000', reference(env.id, '2024-03-01', 'Full').properties.defaultDomain)
            }
            {
              name: 'CODENEXUS_API_KEY'
              secretRef: 'codenexus-api-key'
            }
            {
              name: 'LLM_STUB'
              value: '1'
            }
            {
              name: 'LLM_ENABLED'
              value: '0'
            }
            {
              name: 'MCP_TIMEOUT'
              value: '5.0'
            }
            {
              name: 'QUARANTINE_PATH'
              value: '/app/logs/quarantine.jsonl'
            }
          ]
        }
      ]
    }
  }
}

// Outputs
output webFqdn string = webGateway.properties.configuration.ingress.fqdn
output mcpEnvironmentId string = env.id