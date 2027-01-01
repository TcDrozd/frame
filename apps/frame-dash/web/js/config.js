// Stack outputs from `sam deploy` (CloudFormation stack "frame-dash").
// Update these after a fresh deploy: aws cloudformation describe-stacks
// --stack-name frame-dash --query 'Stacks[0].Outputs'
export const CONFIG = {
  apiUrl: "https://c7a3s6xa25.execute-api.us-east-1.amazonaws.com",
  cognitoDomain: "https://frame-dash-tcd.auth.us-east-1.amazoncognito.com",
  clientId: "iim2fupur0j4vmiko4cuf214a",
  // Never put the manifest address here: this file is public, both in the repo
  // and on the dashboard's site. Status shows the key after sign-in instead.
};
