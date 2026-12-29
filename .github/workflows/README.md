# GitHub Actions Workflows

## CI (`ci.yml`)

Runs on every pull request to `main` and every push to `main`. Three jobs:

1. **Workflow policy:** every GitHub Action must be pinned to a commit.
2. **Python quality and tests:** fatal errors (flake8), known vulnerable packages (pip-audit), high-severity code issues (bandit), then `pytest`. The provider SDKs talk to a local test server, so no paid API is called. The job starts PostgreSQL and Redis, but no collected test uses them today.
3. **Terraform static validation:** format, `init` without a backend, and `validate`. There is no plan and no cloud login.

CI does not build an image and does not deploy.

## Deploy to Azure (`deploy-azure.yml`): retired

The Azure subscription for this project no longer exists. The start on every push to `main` was removed on 16 May 2026.

The workflow can only be started by hand. Its first job stops unless you type `deploy-retired-azure` and a `Dockerfile` exists. The repository has no `Dockerfile`, so today it always stops there.

The rest of this page is kept for anyone who wants to restore the deployment. It describes the old setup, not something that is running.

## Required GitHub Secrets

Configure these in your repository settings under Settings → Secrets and variables → Actions:

### Azure Authentication (OIDC)
- `AZURE_CLIENT_ID` - Azure AD application client ID
- `AZURE_TENANT_ID` - Azure AD tenant ID
- `AZURE_SUBSCRIPTION_ID` - Azure subscription ID

### Terraform State Storage
- `TF_STATE_RESOURCE_GROUP` - Resource group for Terraform state
- `TF_STATE_STORAGE_ACCOUNT` - Storage account name for state
- `TF_STATE_CONTAINER` - Container name for state (usually "tfstate")

### Application Configuration
- `DISCORD_TOKEN` - Discord bot token
- `BOT_OWNER_ID` - Discord user ID of bot owner
- `BOT_APPLICATION_ID` - Discord application ID
- `ALERT_EMAIL` - Email for alerts

### API Keys (at least one required)
- `OPENAI_API_KEY` - OpenAI API key
- `ANTHROPIC_API_KEY` - Anthropic (Claude) API key
- `GOOGLE_AI_API_KEY` - Google AI (Gemini) API key

### Quiz Prompts
- `STANDARD_PROMPT` - Standard quiz prompt template
- `EDUCATIONAL_PROMPT` - Educational quiz prompt template
- `TRIVIA_PROMPT` - Trivia quiz prompt template
- `CHALLENGE_PROMPT` - Challenge quiz prompt template
- `TRUE_FALSE_PROMPT` - True/false quiz prompt template

## Setting Up Secrets

1. Go to your repository on GitHub
2. Navigate to Settings → Secrets and variables → Actions
3. Click "New repository secret"
4. Add each secret with its name and value

### Azure Setup (One-time)

Before the deploy can run, you need to set up Azure OIDC authentication:

```bash
# Create Azure AD app for GitHub Actions
az ad app create --display-name "quiz-bot-github-oidc"
APP_ID=$(az ad app list --display-name "quiz-bot-github-oidc" --query [].appId -o tsv)
az ad sp create --id $APP_ID

# Configure GitHub repository access
APP_OBJECT_ID=$(az ad app show --id $APP_ID --query id -o tsv)
az ad app federated-credential create --id $APP_OBJECT_ID --parameters @- <<EOF
{
  "name": "github-deploy-main",
  "issuer": "https://token.actions.githubusercontent.com",
  "subject": "repo:YOUR_GITHUB_USERNAME/quiz-bot:ref:refs/heads/main",
  "audiences": ["api://AzureADTokenExchange"]
}
EOF

# Grant permissions
SUBSCRIPTION_ID=$(az account show --query id -o tsv)
az role assignment create --assignee $APP_ID --role Contributor --scope /subscriptions/$SUBSCRIPTION_ID

# Display values for GitHub Secrets
echo "AZURE_CLIENT_ID: $APP_ID"
echo "AZURE_TENANT_ID: $(az account show --query tenantId -o tsv)"
echo "AZURE_SUBSCRIPTION_ID: $SUBSCRIPTION_ID"
```

### Terraform State Storage Setup

```bash
# Create storage for Terraform state
az group create --name tfstate-rg --location eastus
STORAGE_ACCOUNT="tfstate$(date +%s)"
az storage account create --name $STORAGE_ACCOUNT --resource-group tfstate-rg --sku Standard_LRS
az storage container create --name tfstate --account-name $STORAGE_ACCOUNT

echo "TF_STATE_RESOURCE_GROUP: tfstate-rg"
echo "TF_STATE_STORAGE_ACCOUNT: $STORAGE_ACCOUNT"
echo "TF_STATE_CONTAINER: tfstate"
```

## Running Workflows

CI starts by itself. After the prerequisites are restored, start the deploy by hand:

1. Open the Actions tab and select "Deploy to Azure (retired, manual recovery only)"
2. Click "Run workflow" and choose the branch
3. Type `deploy-retired-azure` and confirm

## Monitoring Deployments

1. **GitHub Actions**: Check the Actions tab for workflow status
2. **Azure Portal**: View resources at https://portal.azure.com
3. **Container App Logs**: 
   ```bash
   az containerapp logs show --name quiz-bot-app --resource-group quiz-bot-rg
   ```

## Troubleshooting

### Common Issues

1. **Authentication Failures**
   - Verify Azure credentials are correct
   - Check OIDC federation is configured properly
   - Ensure service principal has required permissions

2. **Terraform State Lock**
   - Another deployment might be running
   - Manually unlock if needed: `terraform force-unlock <lock-id>`

3. **Docker Build Failures**
   - Check Dockerfile syntax
   - Verify all required files are present
   - Check for large files that shouldn't be in the image

4. **Deployment Failures**
   - Check Azure Container Apps logs
   - Verify all environment variables are set
   - Check database connectivity
